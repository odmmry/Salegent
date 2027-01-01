"""隔离会话库和 OpenAI HTTP 流，经真实 Vite 代理检查响应、停止和续传。"""
import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time

import httpx
import uvicorn
from openai import AsyncOpenAI

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"agent"))
os.environ.update(OPENAI_API_KEY="offline", OPENAI_MODEL_ID="offline",
                  OPENAI_BASE_URL="http://127.0.0.1:1/v1", SALEGENT_REDIS_ENABLED="false",
                  SALEGENT_MODEL_STREAM="true")
from app.api import chat
from app.main import app


def frame(delta, finish=None):
    row = dict(id="offline", model="offline", created=1, object="chat.completion.chunk",
               choices=[dict(delta=delta, finish_reason=finish, index=0)])
    return ("data: " + json.dumps(row, ensure_ascii=False) + "\n\n").encode()


calls = []


class SlowReply(httpx.AsyncByteStream):
    def __init__(self, number):
        self.number = number

    async def __aiter__(self):
        await asyncio.sleep(.15)
        if self.number == 5:
            tool = dict(index=0, type="function", id="private", function=dict(
                name="update_needs", arguments='{"budget_yuan":6000}'))
            yield frame({"tool_calls":[tool]}, "tool_calls")
        elif self.number == 6:
            await asyncio.sleep(.45)
            yield frame({"content":"好的。"}, "stop")
        else:
            yield frame({"reasoning_content":"不可展示的内部片段"})
            yield frame({"content":"你好"})
            yield frame({"content":"！"})
            await asyncio.sleep(4 if self.number == 2 else 1.4)
            yield frame({"content":"想看什么？"}, "stop")
        yield b"data: [DONE]\n\n"


def upstream(request):
    assert json.loads(request.content)["stream"]
    calls.append(1)
    return httpx.Response(200, headers={"content-type":"text/event-stream"}, stream=SlowReply(len(calls)))


def offline_model(**kw):
    return AsyncOpenAI(**kw, http_client=httpx.AsyncClient(transport=httpx.MockTransport(upstream)))


with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock:
    chat.AsyncOpenAI = offline_model
    chat.sessions = chat.ChatSessions(Path(tmp)/"test.db")
    sock.bind(("127.0.0.1", 0))
    address = f"http://127.0.0.1:{sock.getsockname()[1]}"
    server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False))
    thread = threading.Thread(target=server.run, kwargs={"sockets":[sock]}, daemon=True)
    thread.start()
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    vite = subprocess.Popen(["node","node_modules/vite/bin/vite.js","--port",str(port)],
                            cwd=ROOT/"frontend",env=dict(os.environ, AGENT_URL=address))
    try:
        with httpx.Client(trust_env=False) as client:
            for _ in range(100):
                try:
                    if server.started and client.get(url).is_success:
                        break
                except httpx.TransportError:
                    pass
                time.sleep(.1)
            else:
                raise RuntimeError("测试服务未启动")
        subprocess.run(["node","scripts/browser/check-stream.cjs"], cwd=ROOT,
                       env=dict(os.environ, STREAM_WEB=url), check=True, timeout=60)
        assert len(calls) == 6, "续订或刷新触发了额外模型调用"
        with chat.sessions.connection() as db:
            result = dict(db.execute("SELECT status,count(*) FROM stream_runs GROUP BY status"))
            assert result == {"done":4, "cancelled":1}, result
            assert db.execute("SELECT count(*) FROM receipts").fetchone() == (4,)
            assert not db.execute("SELECT id FROM stream_runs WHERE events!='[]'").fetchone()
        print("PASS 5 次请求，4 次完成，1 次取消。刷新和断线没有额外推理，取消没有写回执。")
    finally:
        vite.terminate()
        vite.wait(timeout=5)
        server.should_exit = True
        thread.join(timeout=5)
