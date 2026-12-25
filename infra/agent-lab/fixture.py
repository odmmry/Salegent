"""仅替代推理供应商。通过闸门控制慢请求，独立计数实际进入的推理和落库结果。"""
import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3

from fastapi import FastAPI

app = FastAPI()
calls = 0
delay = 0.12
gate = asyncio.Event()
gate.set()
blocked = 0


@app.post("/control")
async def control(hold: bool = False, slow: bool = False):
    global delay
    delay = 0.35 if slow else 0.12
    if hold:
        gate.clear()
    else:
        gate.set()
    return {"calls": calls}


@app.get("/stats")
def stats():
    counts = {}
    if Path("/data/sessions.sqlite3").exists():
        with closing(sqlite3.connect("file:/data/sessions.sqlite3?mode=ro", uri=True)) as db:
            for table in ("chats", "turns", "receipts"):
                counts[table] = db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    return dict(calls=calls, blocked=blocked, **counts)


@app.post("/v1/chat/completions")
async def completion(request: dict):
    global calls, blocked
    if request["model"] != "simulated":
        raise ValueError("unexpected model")
    calls += 1
    current = calls
    if not gate.is_set() and not blocked:
        blocked += 1
        try:
            await asyncio.wait_for(gate.wait(), timeout=9)
        finally:
            blocked -= 1
    await asyncio.sleep(delay)
    return dict(id=f"lab-{current}", object="chat.completion", created=1, model="simulated",
                choices=[dict(index=0, finish_reason="stop",
                              message=dict(role="assistant", content="你好，我是购物助手。"))])
