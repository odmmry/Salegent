"""本机任务表和版本指针。解析与向量计算在事务外进行，每个业务范围有独立的发布版本号。"""
from contextlib import contextmanager
from datetime import date
import json
import os
from pathlib import Path
import sqlite3
from time import time
from uuid import uuid4

from app.knowledge.document import Draft, GuideMetadata
from app.knowledge.service_docs import ServiceDraft
from pydantic import TypeAdapter

from app.rag.guide_index import ROOT


DOCUMENT = TypeAdapter(Draft | ServiceDraft)


def stored_draft(raw):
    """旧文本稿带有空 pdf 字段。历史分页稿只读元数据，沿用已经审核的分段。"""
    data = json.loads(raw)
    if data.pop("pdf", None) is not None:
        data.pop("body", None)
        return GuideMetadata.model_validate(data)
    return DOCUMENT.validate_python(data)


def location():
    return Path(os.getenv("SALEGENT_GUIDE_DB", ROOT/".tools/knowledge/guides.sqlite3"))


class Conflict(Exception):
    pass


@contextmanager
def connection(path, write=False):
    db = sqlite3.connect(path, timeout=3, isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        if write:
            db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()
    finally:
        db.close()


class Library:
    def __init__(self, path=None):
        self.path = Path(path or location())
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with connection(self.path) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS jobs(
                  id INTEGER PRIMARY KEY, slot TEXT NOT NULL, base INTEGER NOT NULL, digest TEXT NOT NULL,
                  author INTEGER NOT NULL, created INTEGER NOT NULL, draft TEXT NOT NULL,
                  status TEXT NOT NULL DEFAULT 'queued', attempts INTEGER NOT NULL DEFAULT 0,
                  lease TEXT, deadline REAL, error TEXT, built INTEGER NOT NULL DEFAULT 0,
                  UNIQUE(slot,base,digest));
                CREATE TABLE IF NOT EXISTS vectors(
                  hash TEXT PRIMARY KEY, embedding BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS chunks(
                  job INTEGER REFERENCES jobs(id), position INTEGER, heading TEXT NOT NULL,
                  body TEXT NOT NULL, hash TEXT REFERENCES vectors(hash), PRIMARY KEY(job,position));
                CREATE TABLE IF NOT EXISTS heads(
                  slot TEXT PRIMARY KEY, revision INTEGER NOT NULL, active INTEGER REFERENCES jobs(id));
                CREATE TABLE IF NOT EXISTS events(
                  slot TEXT NOT NULL, revision INTEGER NOT NULL, job INTEGER REFERENCES jobs(id),
                  action TEXT NOT NULL, actor INTEGER NOT NULL, created INTEGER NOT NULL,
                  PRIMARY KEY(slot,revision));
                CREATE INDEX IF NOT EXISTS claimable ON jobs(status,deadline);
            """)
            # 兼容旧版段落，旧资料 page 为 NULL。并发初始化时在写锁内再检查。
            if not self.has_pages(db):
                db.execute("BEGIN IMMEDIATE")
                if not self.has_pages(db):
                    db.execute("ALTER TABLE chunks ADD COLUMN page INTEGER")

    @staticmethod
    def has_pages(db):
        return any(row["name"] == "page" for row in db.execute("PRAGMA table_info(chunks)"))

    def submit(self, draft, actor, expected):
        draft.check()
        with connection(self.path, True) as db:
            db.execute("INSERT OR IGNORE INTO heads VALUES(?,0,NULL)", (draft.slot,))
            rev = db.execute("SELECT revision FROM heads WHERE slot=?", (draft.slot,)).fetchone()[0]
            if rev != expected:
                raise Conflict("当前资料已更新，请刷新并核对版本")
            args = (draft.slot, rev, draft.digest())
            existing = db.execute("SELECT id,status FROM jobs WHERE slot=? AND base=? AND digest=?", args).fetchone()
            if existing:
                if existing["status"] == "rejected":
                    raise Conflict("该稿件已被驳回，请修改内容后再提交")
                return existing["id"]
            return db.execute("INSERT INTO jobs(slot,base,digest,author,created,draft) VALUES(?,?,?,?,?,?)",
                              (*args, actor, int(time()), draft.model_dump_json())).lastrowid

    def claim(self):
        with connection(self.path, True) as db:
            now = time()
            db.execute("""UPDATE jobs SET status='failed',error='任务连续超时，请检查 Worker 后重试',lease=NULL
                          WHERE status='building' AND deadline<=? AND attempts>=3""", (now,))
            while True:
                job = db.execute("""SELECT * FROM jobs WHERE status='queued' OR
                                  (status='building' AND deadline<=?) ORDER BY id LIMIT 1""", (now,)).fetchone()
                if job is None:
                    return None
                draft = stored_draft(job["draft"])
                if isinstance(draft, (Draft, ServiceDraft)):
                    break
                # 已下线的旧格式不能再构建，也不应堵住后面的文本任务。
                db.execute("""UPDATE jobs SET status='rejected',error='请改用文本重新提交',
                              lease=NULL,deadline=NULL WHERE id=?""", (job["id"],))
            lease = uuid4().hex
            db.execute("""UPDATE jobs SET status='building',attempts=attempts+1,deadline=?,lease=?
                          WHERE id=?""", (now+120, lease, job["id"]))
            return job["id"], lease, draft

    def cached(self, hashes):
        with connection(self.path) as db:
            return {h for h in hashes if db.execute("SELECT 1 FROM vectors WHERE hash=?", (h,)).fetchone()}

    def finish(self, job, lease, chunks=(), vectors=None, error=None):
        """失去租约的进程不得覆盖接管者。分段、向量和待审核状态同时提交。"""
        if not chunks and not error:
            raise ValueError("不能提交空索引")
        with connection(self.path, True) as db:
            changed = db.execute("""UPDATE jobs SET status=?,error=?,lease=NULL,deadline=NULL,built=?
                       WHERE id=? AND lease=? AND status='building' AND deadline>?""",
                       ("failed" if error else "ready", error, len(vectors or {}), job, lease, time()))
            if changed.rowcount != 1:
                return False
            if not error:
                db.executemany("INSERT OR IGNORE INTO vectors VALUES(?,?)", (vectors or {}).items())
                db.executemany("INSERT INTO chunks(job,position,heading,body,hash) VALUES(?,?,?,?,?)",
                               [(job,i,*chunk) for i,chunk in enumerate(chunks)])
            return True

    def decide(self, job, action, expected, actor):
        with connection(self.path, True) as db:
            row = db.execute("SELECT j.*,h.revision,h.active FROM jobs j JOIN heads h USING(slot) WHERE j.id=?",
                             (job,)).fetchone()
            if not row or expected != row["revision"]:
                raise Conflict("资料不存在或已发生变化，请刷新")
            state = row["status"]
            draft = stored_draft(row["draft"])
            if action == "retry" and state == "failed":
                if not isinstance(draft, (Draft, ServiceDraft)):
                    raise Conflict("请改用文本重新提交")
                if row["base"] != expected:
                    raise Conflict("资料版本已变化，请重新提交任务")
                draft.check()
                db.execute("UPDATE jobs SET status='queued',attempts=0,error=NULL WHERE id=?", (job,))
                return
            if action == "reject" and state == "ready":
                db.execute("UPDATE jobs SET status='rejected' WHERE id=?", (job,))
                return
            if action == "publish" and state == "ready":
                if row["base"] != expected:
                    raise Conflict("编制期间已有其他版本发布，请重新提交并审核")
                db.execute("UPDATE jobs SET status='published' WHERE id=?", (job,))
            elif action == "restore" and state == "published" and row["active"] != job:
                pass
            elif action == "withdraw" and row["active"] == job:
                pass
            else:
                raise Conflict("当前状态不能执行该操作，请刷新")
            if action != "withdraw":
                draft.check()
                # 通用资料会进入每个平台的检索范围，同一主题不能并存两套生效口径。
                overlap = isinstance(draft, GuideMetadata) and db.execute("""
                    SELECT 1 FROM heads h JOIN jobs j ON h.active=j.id
                    WHERE h.slot<>? AND json_extract(j.draft,'$.product')=?
                    AND lower(json_extract(j.draft,'$.release'))=?
                    AND json_extract(j.draft,'$.topic')=?
                    AND (?='all' OR json_extract(j.draft,'$.platform')='all')
                    AND json_extract(j.draft,'$.expires')>? LIMIT 1""",
                    (draft.slot,draft.product,draft.release.casefold(),draft.topic,
                     draft.platform,date.today().isoformat())).fetchone()
                if overlap:
                    raise Conflict("已有生效的通用或分平台资料，请先撤下重叠范围")
                if not db.execute("SELECT 1 FROM chunks WHERE job=?", (job,)).fetchone():
                    raise Conflict("索引为空，不能发布")
            db.execute("UPDATE heads SET revision=revision+1,active=? WHERE slot=?",
                       (None if action=="withdraw" else job, row["slot"]))
            db.execute("INSERT INTO events VALUES(?,?,?,?,?,?)",
                       (row["slot"], expected+1, job, action, actor, int(time())))

    def overview(self):
        with connection(self.path) as db:
            db.execute("BEGIN")
            heads = {r["slot"]: r["revision"] for r in db.execute("SELECT * FROM heads")}
            jobs = []
            for row in db.execute("""SELECT j.id,j.slot,j.base,j.author,j.created,j.status,j.error,j.built,
                                  j.draft,h.active,h.revision,(SELECT count(*) FROM chunks WHERE job=j.id) AS count
                                  FROM jobs j JOIN heads h USING(slot) ORDER BY j.id DESC"""):
                item = dict(row)
                draft = json.loads(item.pop("draft"))
                draft.pop("body",None)
                draft.pop("pdf", None)
                item.update(draft, expired=draft["expires"] <= date.today().isoformat())
                jobs.append(item)
            events = [dict(r) for r in db.execute("SELECT * FROM events ORDER BY rowid DESC LIMIT 20")]
            return dict(jobs=jobs, revisions=heads, events=events)

    def preview(self, job):
        with connection(self.path) as db:
            parts = [dict(r) for r in db.execute("SELECT heading,body,page FROM chunks WHERE job=? ORDER BY position",(job,))]
            if parts:
                draft = json.loads(db.execute("SELECT draft FROM jobs WHERE id=?", (job,)).fetchone()[0])
                if draft.get("kind") in ("case", "policy"):
                    # 审核者应看到实际回读的全文，包括未单独索引的标题和例外。
                    parts[0]["parent"] = draft["body"]
            return parts
