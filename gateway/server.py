"""本地模拟支付平台。独立进程和 SQLite 文件，不连接商城数据库。"""
import hashlib
import hmac
import json
import logging
import os
import socket
import sqlite3
import sys
import threading
import time
import urllib.request
import uuid
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = Path(os.environ.get("GATEWAY_DB", ROOT / ".tools/db/gateway.sqlite"))
KEY = os.getenv("SALEGENT_GATEWAY_KEY", "").encode() or (ROOT / ".tools/db/gateway-key").read_bytes().strip()
CALLBACK = os.environ.get("GATEWAY_CALLBACK", "http://127.0.0.1:18080/api/payment/notify")
SCENARIOS = {"SUCCESS", "DECLINE", "DELAYED", "DUPLICATE", "LOST", "DROP_RESPONSE"}


def sign(kind, timestamp, body):
    message = f"{kind}\n{timestamp}\n".encode() + body
    return hmac.new(KEY, message, hashlib.sha256).hexdigest()


def headers(kind, body):
    stamp = str(int(time.time()))
    return {"Content-Type": "application/json", "X-Time": stamp, "X-Sign": sign(kind, stamp, body)}


def connect():
    db = sqlite3.connect(DB, timeout=3)
    db.row_factory = sqlite3.Row
    return db


def initialize():
    with closing(connect()) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS payment (
                paymentId TEXT PRIMARY KEY, orderId TEXT NOT NULL, amountFen INTEGER NOT NULL,
                currency TEXT NOT NULL, scenario TEXT NOT NULL, deadline INTEGER NOT NULL,
                status TEXT NOT NULL, settleAt INTEGER NOT NULL, transactionId TEXT UNIQUE,
                notifyAt INTEGER, remaining INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS refund (
                refundId TEXT PRIMARY KEY, paymentId TEXT NOT NULL, amountFen INTEGER NOT NULL,
                receipt TEXT UNIQUE NOT NULL
            );
            CREATE INDEX IF NOT EXISTS refund_payment ON refund(paymentId);
            CREATE INDEX IF NOT EXISTS statement_order ON payment(orderId);
            CREATE INDEX IF NOT EXISTS due ON payment(status,settleAt);
            CREATE INDEX IF NOT EXISTS callbacks ON payment(notifyAt);
        """)


def import_legacy(lines):
    """旧平台已结算的交易仅作归档，尚未结算的交易沿用原定时间。"""
    with closing(connect()) as db, db:
        for line in lines:
            db.execute("""INSERT INTO payment(paymentId,orderId,amountFen,currency,scenario,deadline,
                       status,settleAt,transactionId) VALUES(?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(paymentId) DO NOTHING""", json.loads(line))


def refund(db, key, data):
    """同一笔收款的余额检查和退款记账串行完成。响应丢失后可凭原号取回回执。"""
    rid = str(uuid.UUID(data["refundId"]))
    amount = data["amountFen"]
    db.execute("BEGIN IMMEDIATE")
    payment = db.execute("SELECT * FROM payment WHERE paymentId=?", (key,)).fetchone()
    if (not payment or payment["status"] != "SUCCESS" or type(amount) is not int or amount <= 0
            or any(payment[k] != data[k] for k in ("orderId", "transactionId", "currency"))):
        raise ValueError()
    old = db.execute("SELECT * FROM refund WHERE refundId=?", (rid,)).fetchone()
    if old:
        if old["paymentId"] != key or old["amountFen"] != amount:
            raise ValueError()
        receipt = old["receipt"]
    else:
        used = db.execute("SELECT COALESCE(SUM(amountFen),0) FROM refund WHERE paymentId=?", (key,)).fetchone()[0]
        if used + amount > payment["amountFen"]:
            raise ValueError()
        receipt = str(uuid.uuid4())
        db.execute("INSERT INTO refund VALUES(?,?,?,?)", (rid, key, amount, receipt))
    return dict(data, receipt=receipt, status="REFUNDED"), not old and payment["scenario"] == "DROP_RESPONSE"


def process(path, data):
    """同号重试只返回首次受理结果。截止后首次到达的请求持久化为拒付。"""
    if path == "/statement":
        # 按订单读独立账本，不触发结算、通知或退款。整张账单来自一次查询。
        order = str(uuid.UUID(data["orderId"]))
        with closing(connect()) as db:
            rows = db.execute("""SELECT paymentId,orderId,amountFen,currency,status,transactionId
                                 FROM payment WHERE orderId=? ORDER BY paymentId""", (order,))
            return {"orderId": order, "payments": [dict(row) for row in rows]}, False
    key = str(uuid.UUID(data["paymentId"]))
    with closing(connect()) as db, db:
        if path == "/refund":
            return refund(db, key, data)
        if path == "/submit":
            order = str(uuid.UUID(data["orderId"]))
            amount, scenario, deadline = data["amountFen"], data["scenario"], data["deadline"]
            if type(amount) is not int or amount <= 0 or type(deadline) is not int or scenario not in SCENARIOS:
                raise ValueError()
            db.execute("BEGIN IMMEDIATE")
            now = int(time.time())
            status = "PROCESSING" if now < deadline else "FAILED"
            values = (order, amount, scenario, deadline)
            inserted = db.execute("""INSERT INTO payment(paymentId,orderId,amountFen,scenario,deadline,
                currency,status,settleAt) VALUES(?,?,?,?,?,'CNY',?,?)
                ON CONFLICT(paymentId) DO NOTHING""",
                (key, *values, status, now + (15 if scenario == "DELAYED" else 1))).rowcount
        row = db.execute("SELECT * FROM payment WHERE paymentId=?", (key,)).fetchone()
        if not row:
            return None, False
        if path == "/submit" and values != tuple(row[k] for k in ("orderId","amountFen","scenario","deadline")):
            raise ValueError()
        result = {k: row[k] for k in ("paymentId","orderId","amountFen","currency","status","transactionId")}
        return result, path == "/submit" and inserted == 1 and scenario == "DROP_RESPONSE"


class Gateway(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_error(404) if self.path != "/health" else self.reply(b'{"status":"ok"}')

    def reply(self, body):
        self.send_response(200)
        for key, value in headers("result", body).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path not in ("/submit", "/query", "/refund", "/statement"):
            return self.send_error(404)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 4096:
                return self.send_error(400)
            body = self.rfile.read(size)
            stamp = self.headers.get("X-Time", "0")
            if abs(time.time() - int(stamp)) > 60 or not hmac.compare_digest(
                    sign(self.path, stamp, body), self.headers.get("X-Sign", "")):
                return self.send_error(401)
            result, drop = process(self.path, json.loads(body))
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
            return self.send_error(400)
        if drop:
            # 已提交数据库事务，故意断开 TCP 连接，让调用方无法从本次响应判断结果。
            self.close_connection = True
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        self.reply(json.dumps(result).encode())


def tick():
    """结算和待通知记录一起提交。网络请求放在事务外，失败后继续投递。"""
    now = int(time.time())
    with closing(connect()) as db:
        with db:
            rows = db.execute("SELECT * FROM payment WHERE status='PROCESSING' AND settleAt<=? LIMIT 100", (now,))
            for row in rows.fetchall():
                ok = row["scenario"] != "DECLINE"
                count = {"LOST": 0, "DUPLICATE": 2}.get(row["scenario"], 1)
                db.execute("""UPDATE payment SET status=?,transactionId=?,notifyAt=?,remaining=?
                            WHERE paymentId=? AND status='PROCESSING'""",
                           ("SUCCESS" if ok else "FAILED", str(uuid.uuid4()) if ok else None,
                            now if count else None, count, row["paymentId"]))
        due = db.execute("SELECT * FROM payment WHERE notifyAt<=? ORDER BY notifyAt LIMIT 20", (now,)).fetchall()
        for row in due:
            body = row["paymentId"].encode()
            req = urllib.request.Request(CALLBACK, data=body, headers=headers("notify", body))
            try:
                with urllib.request.urlopen(req, timeout=2) as response:
                    acknowledged = response.status == 204
            except OSError:
                acknowledged = False
            remaining = row["remaining"] - int(acknowledged)
            retry = int(time.time()) + (1 if acknowledged else 5)
            with db:
                db.execute("UPDATE payment SET remaining=?,notifyAt=? WHERE paymentId=?",
                           (remaining, retry if remaining else None, row["paymentId"]))


def worker():
    while True:
        try:
            tick()
        except Exception:
            logging.exception("模拟平台结算或通知异常")
        time.sleep(.5)


if __name__ == "__main__":
    os.umask(0o077)
    initialize()
    if sys.argv[1:] == ["--import"]:
        import_legacy(sys.stdin)
    else:
        server = ThreadingHTTPServer((os.getenv("GATEWAY_BIND","127.0.0.1"), int(os.getenv("GATEWAY_PORT", "18082"))), Gateway)
        threading.Thread(target=worker, daemon=True).start()
        server.serve_forever()
