"""同机多进程共享的短期运行日志。只保存展示事件，最终内容始终读取会话回执。"""
import json
import time
from hashlib import sha256

from app.session.store import StaleSession


class RunJournal:
    # 一次排队最多 45s，推理最多 30s，额外留出鉴权、读写和清理时间。
    max_seconds = 110
    retention = 3600

    def __init__(self, sessions, binding, request_id):
        self.sessions = sessions
        self.binding = binding
        self.key = sha256(repr((binding, request_id)).encode()).hexdigest()

    def reserve(self, receipt, fingerprint, trace):
        now = time.time()
        with self.sessions.connection() as db:
            db.execute("DELETE FROM stream_runs WHERE created < ?", (now - self.retention,))
            created = db.execute("""INSERT INTO stream_runs
                (id, receipt, fingerprint, trace, created, status)
                VALUES (?,?,?,?,?,'running') ON CONFLICT(id) DO NOTHING""",
                (self.key, receipt, fingerprint, trace, now)).rowcount
            if not created:
                row = db.execute("SELECT fingerprint FROM stream_runs WHERE id=?", (self.key,)).fetchone()
                if row[0] != fingerprint:
                    raise StaleSession
            return bool(created)

    def append(self, event):
        with self.sessions.connection() as db:
            return db.execute("""UPDATE stream_runs SET seq=seq+1,
                events=json_insert(events,'$[#]',json(?)) WHERE id=? AND status='running'""",
                (json.dumps(event, ensure_ascii=False), self.key)).rowcount

    def finish(self, status, error=None):
        # 与 ChatSessions.commit 竞争同一行。已提交的回复不能被迟到的取消覆盖。
        with self.sessions.connection() as db:
            db.execute("""UPDATE stream_runs SET status=?, error=?, events='[]'
                WHERE id=? AND status='running'""", (status, json.dumps(error), self.key))
            row = db.execute("SELECT status FROM stream_runs WHERE id=?", (self.key,)).fetchone()
            return row[0] if row else None

    def interrupted(self):
        with self.sessions.connection() as db:
            return bool(db.execute("SELECT 1 FROM stream_runs WHERE id=? AND status IN ('cancelled','failed')",
                                   (self.key,)).fetchone())

    def read(self, after):
        now = time.time()
        with self.sessions.connection() as db:
            row = db.execute("""SELECT created,status,trace,seq,events,error,receipt,fingerprint
                FROM stream_runs WHERE id=? AND created>=?""", (self.key, now-self.retention)).fetchone()
        if not row:
            return None
        created, status, trace, seq, events, error, receipt, fingerprint = row
        if status == "running" and now-created > self.max_seconds:
            self.finish("failed", dict(status=503, detail="处理已中断，请重新提问。"))
            return self.read(after)
        if after > seq:
            raise StaleSession
        return dict(status=status, trace=trace, seq=seq, events=json.loads(events)[after:],
                    error=json.loads(error) if error else None, receipt=receipt, fingerprint=fingerprint)
