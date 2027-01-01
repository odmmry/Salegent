"""本地会话日志与可恢复快照。模型调用不持有数据库事务。"""
from contextlib import contextmanager, closing
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
from secrets import token_urlsafe
import sqlite3
import time
from threading import Lock

from app.session.context import ChatContext
from app.shopping.filters import present_options
from app.infrastructure.observability import revision_conflict


_file_creation = Lock()


def _ensure_session_file(path):
    """只在首次建库时用受限权限创建文件，避免额外关闭同一文件导致本进程丢失 SQLite 锁。"""
    with _file_creation:
        if path.exists():
            return
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        except FileExistsError:
            return  # 另一个进程抢先完成创建
        os.close(fd)


def _load_context(snapshot):
    """兼容旧版快照，保留当前条件和对话历史，下次写入时自然移除废弃字段。"""
    data = json.loads(snapshot)
    data.pop("previous_selections", None)
    return ChatContext(**data)


class StaleSession(Exception):
    pass


class StalePlan(Exception):
    """读取的长期方案在本轮完成前已更改、删除或过期。"""


def check_plan_version(db, guard):
    if guard is None:
        return
    owner, version = guard
    live = db.execute("SELECT version FROM plans WHERE owner=? AND expires>?", (owner, time.time())).fetchone()
    if version != (live[0] if live else None):
        raise StalePlan


class ChatSessions:
    def __init__(self, path=None, ttl=7 * 86400):
        self.path = Path(path or Path(__file__).resolve().parents[3] / ".tools/chat/sessions.sqlite3")
        self.ttl = ttl

    @contextmanager
    def connection(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _ensure_session_file(self.path)
        with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("""CREATE TABLE IF NOT EXISTS chats (
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, expires REAL NOT NULL,
                revision INTEGER NOT NULL, snapshot TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS turns (
                chat TEXT REFERENCES chats(id) ON DELETE CASCADE,
                revision INTEGER, payload TEXT NOT NULL, PRIMARY KEY(chat, revision))""")
            db.execute("""CREATE TABLE IF NOT EXISTS receipts (
                id TEXT PRIMARY KEY, chat TEXT REFERENCES chats(id) ON DELETE CASCADE,
                revision INTEGER NOT NULL, fingerprint TEXT NOT NULL, answer TEXT NOT NULL,
                expires REAL NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS receipt_expiry ON receipts(expires)")
            db.execute("CREATE INDEX IF NOT EXISTS chat_owner_expiry ON chats(owner, expires DESC, id DESC)")
            db.execute("""CREATE TABLE IF NOT EXISTS stream_runs (
                id TEXT PRIMARY KEY, receipt TEXT NOT NULL, fingerprint TEXT NOT NULL,
                trace TEXT NOT NULL, created REAL NOT NULL, status TEXT NOT NULL,
                seq INTEGER NOT NULL DEFAULT 0, events TEXT NOT NULL DEFAULT '[]', error TEXT)""")
            db.execute("CREATE INDEX IF NOT EXISTS run_expiry ON stream_runs(created)")
            yield db

    def bind_account(self, token, account):
        """旧记录仅凭仍有效的原登录凭证迁移。游客必须在原对话里明确续聊才转交。"""
        binding = "account:" + account
        old = sha256(("chat:" + token).encode()).hexdigest()
        owner = sha256(binding.encode()).hexdigest()
        with self.connection() as db:
            if db.execute("SELECT 1 FROM chats WHERE owner=? LIMIT 1", (old,)).fetchone():
                db.execute("UPDATE chats SET owner=? WHERE owner=? AND expires>?", (owner, old, time.time()))
        return binding

    def conversations(self, binding, before=None, limit=20):
        """列表只读首句作为标题，按最后写入时间和会话编号翻页。查看不会续期。"""
        owner = sha256(binding.encode()).hexdigest()
        cursor = "AND (c.expires,c.id) < (?,?)" if before else ""
        with self.connection() as db:
            rows = db.execute(f"""SELECT c.id,c.revision,c.expires,
                        substr(json_extract(t.payload, '$.question'),1,50)
                    FROM chats c JOIN turns t ON c.id=t.chat AND t.revision=1
                    WHERE c.owner=? AND c.expires>? {cursor}
                    ORDER BY c.expires DESC,c.id DESC LIMIT ?""",
                    (owner, time.time(), *(before or ()), limit + 1)).fetchall()
        items = [dict(continuation=key, revision=version, updated=int(expires-self.ttl),
                      title=title or "购物咨询")
                 for key, version, expires, title in rows[:limit]]
        cursor = None
        if len(rows) > limit:
            key, _, expires, _ = rows[limit - 1]
            cursor = dict(expires=expires, continuation=key)
        return dict(items=items, before=cursor)

    def delete(self, binding, key, revision):
        """只删除本人看到的版本。外键级联移除消息和回执，账号保存的方案独立保留。"""
        owner = sha256(binding.encode()).hexdigest()
        with self.connection() as db:
            deleted = db.execute("DELETE FROM chats WHERE id=? AND owner=? AND revision=? AND expires>?",
                                 (key, owner, revision, time.time()))
            if not deleted.rowcount:
                raise StaleSession

    def load(self, key, bindings):
        owners = {sha256(b.encode()).hexdigest() for b in bindings}
        with self.connection() as db:
            row = db.execute("SELECT owner,revision,snapshot FROM chats WHERE id=? AND expires>?",
                             (key, time.time())).fetchone()
        if not row or row[0] not in owners:
            raise StaleSession
        return row[1], _load_context(row[2])

    def replay(self, binding, receipt, fingerprint):
        """只回放当前身份的已提交响应。会话已前进时让客户端刷新，避免恢复旧确认卡。"""
        owner = sha256(binding.encode()).hexdigest()
        now = time.time()
        with self.connection() as db:
            row = db.execute("""SELECT r.chat,r.answer,r.fingerprint,r.revision,c.revision,c.owner,
                CASE WHEN json_type(r.answer,'$.adjustments')='array' THEN c.snapshot END
                FROM receipts r JOIN chats c ON c.id=r.chat
                WHERE r.id=? AND r.expires>? AND c.expires>?""", (receipt, now, now)).fetchone()
            if not row:
                return None
            key, answer, original, version, current, actual, snapshot = row
            if actual != owner or original != fingerprint or version != current:
                raise StaleSession
            result = json.loads(answer)
            check_plan_version(db, result.pop("_plan_guard", None))
            # 首次提问的响应可能丢失。客户端尚无续接码，按回执关联的会话恢复。
            context = _load_context(snapshot) if snapshot else None
            return present_options(context, dict(result, continuation=key))

    def commit(self, key, binding, revision, context, turn, *, receipt=None, plan_guard=None, run_key=None):
        """同一版本只能提交一次。登录后接管游客会话，游客凭据立即失效。"""
        owner = sha256(binding.encode()).hexdigest()
        snapshot = json.dumps(asdict(context), ensure_ascii=False)
        now = time.time()
        with self.connection() as db:
            db.execute("DELETE FROM receipts WHERE expires<=?", (now,))
            db.execute("DELETE FROM chats WHERE expires<=?", (now,))
            if run_key:
                # 与消息、回执一起提交。即便工作线程已启动，停止先落库就不再写会话。
                updated = db.execute("""UPDATE stream_runs SET status='done', events='[]'
                    WHERE id=? AND receipt=? AND status='running'""", (run_key, receipt[0]))
                if updated.rowcount != 1:
                    raise StaleSession
            # 持有本地 SQLite 写事务后核对版本，防止另一端删除与写回交错。
            check_plan_version(db, plan_guard)
            if not key:
                key = token_urlsafe(24)
                db.execute("INSERT INTO chats VALUES(?,?,?,1,?)", (key, owner, now+self.ttl, snapshot))
            else:
                changed = db.execute("""UPDATE chats SET owner=?, expires=?, revision=revision+1,
                    snapshot=? WHERE id=? AND revision=?""", (owner, now+self.ttl, snapshot, key, revision))
                if not changed.rowcount:
                    # 只有版本确实不同才告警，过期、身份变更、回执冲突都不计入。
                    row = db.execute("SELECT revision FROM chats WHERE id=?", (key,)).fetchone()
                    if row and row[0] != revision:
                        revision_conflict(revision, row[0], "chat" if "question" in turn else "card")
                    raise StaleSession
            db.execute("INSERT INTO turns VALUES(?,?,?)", (key, revision+1, json.dumps(turn, ensure_ascii=False)))
            if receipt:
                identity, fingerprint, result = receipt
                if plan_guard:
                    result = dict(result, _plan_guard=plan_guard)
                inserted = db.execute("""INSERT INTO receipts VALUES (?,?,?,?,?,?)
                    ON CONFLICT(id) DO NOTHING""",
                    (identity, key, revision+1, fingerprint, json.dumps(result, ensure_ascii=False), now+86400))
                if not inserted.rowcount:
                    raise StaleSession
        return key

    def transcript(self, key, binding, before=None, *, include_adjustments=False):
        """同一条查询读取最新一轮与对应快照，避免把新选项接在旧回复下。历史分页只读文本。"""
        with self.connection() as db:
            rows = db.execute("""SELECT t.revision,t.payload,c.revision,
                CASE WHEN ? AND t.revision=c.revision AND json_type(t.payload,'$.adjustment_labels')='array'
                     THEN c.snapshot END
                FROM turns t JOIN chats c ON c.id=t.chat
                WHERE c.id=? AND c.owner=? AND c.expires>? AND t.revision<?
                ORDER BY t.revision DESC LIMIT 31""",
                (include_adjustments and before is None, key, sha256(binding.encode()).hexdigest(),
                 time.time(), before or 2**62)).fetchall()
        if not rows:
            raise StaleSession
        turns = []
        for _, payload, _, snapshot in reversed(rows[:30]):
            context = _load_context(snapshot) if snapshot else None
            turns.append(present_options(context, json.loads(payload)))
        return dict(turns=turns, revision=rows[0][2], before=rows[29][0] if len(rows)>30 else None)

    def recall(self, key, binding, keyword):
        """仅从本人当前会话找出用户原话，排除助手猜测和历史交易快照。"""
        with self.connection() as db:
            rows = db.execute("""SELECT json_extract(t.payload,'$.question') FROM turns t
                JOIN chats c ON c.id=t.chat WHERE c.id=? AND c.owner=? AND c.expires>?
                AND instr(lower(json_extract(t.payload,'$.question')),lower(?))>0
                ORDER BY t.revision DESC LIMIT 4""",
                (key, sha256(binding.encode()).hexdigest(), time.time(), keyword)).fetchall()
        return [r[0] for r in rows]
