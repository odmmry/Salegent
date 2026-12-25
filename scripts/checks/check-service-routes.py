"""在随机本机端口验证 Vite、Agent 和模拟商城的独立寻址。无需模型、业务账户或数据库。"""
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time

import httpx

ROOT = Path(__file__).resolve().parents[2]


class Store(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.calls.append(self.path)
        self.send_response({
            "/api/user/product/storefront": 200,
            "/api/user/account/me": 401,
            "/api/admin/employees/knowledge-access": 403,
        }.get(self.path, 404))
        self.end_headers()
        self.wfile.write(b'{"store":"isolated"}')

    def log_message(self, *args):
        pass


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return str(sock.getsockname()[1])


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def run():
    with ExitStack() as stack:
        http = stack.enter_context(httpx.Client(trust_env=False, timeout=3))
        store = stack.enter_context(HTTPServer(("127.0.0.1", 0), Store))
        store.calls = []
        threading.Thread(target=store.serve_forever, daemon=True).start()
        stack.callback(store.shutdown)
        agent_port = port()
        env = dict(os.environ, AGENT_URL="http://127.0.0.1:" + agent_port,
                   SALEGENT_STORE_URL=f"http://127.0.0.1:{store.server_port}",
                   SALEGENT_REDIS_ENABLED="false", OPENAI_API_KEY="")

        def launch(command, cwd, probe):
            process = subprocess.Popen(command, env=env, cwd=ROOT / cwd,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            stack.callback(stop, process)
            for _ in range(100):
                if process.poll() is not None:
                    raise RuntimeError(f"{cwd} 启动失败")
                try:
                    if http.get(probe).status_code == 200:
                        return process
                except httpx.ConnectError:
                    pass
                time.sleep(.1)
            raise RuntimeError(f"{cwd} 启动超时")

        kb_port = port()
        env["SALEGENT_KNOWLEDGE_URL"] = "http://127.0.0.1:" + kb_port
        knowledge = launch([sys.executable, "-m", "uvicorn", "app.knowledge.main:app", "--port", kb_port],
                           "agent", env["SALEGENT_KNOWLEDGE_URL"] + "/health")
        agent = launch([sys.executable, "-m", "uvicorn", "app.main:app", "--port", agent_port],
                       "agent", env["AGENT_URL"] + "/health")
        web_port = port()
        web = "http://127.0.0.1:" + web_port
        launch(["node", "node_modules/vite/bin/vite.js", "--port", web_port], "frontend", web + "/")
        catalog = web + "/api/user/product/storefront"
        identity = web + "/api/user/agent/identity"
        assert http.get(catalog).json() == {"store": "isolated"}
        assert http.post(identity).json() == {"ready": True}
        staff = {"Cookie": "SALEGENT_STAFF=staff", "X-Staff-Session": "a" * 64}
        assert http.get(web + "/api/admin/knowledge", headers=staff).status_code == 403
        assert http.post(web + "/api/user/agent/history", headers={"Cookie": "SALEGENT_ACCESS=buyer"},
                         json={"continuation": "placeholder"}).status_code == 401
        assert store.calls == ["/api/user/product/storefront", "/api/admin/employees/knowledge-access",
                               "/api/user/account/me"], store.calls
        print("PASS 随机端口 Vite + FastAPI + 模拟商城，商品、顾客、员工路由正确")
        assert http.get(env["AGENT_URL"] + "/api/admin/knowledge").status_code == 404
        assert http.post(env["SALEGENT_KNOWLEDGE_URL"] + "/api/user/agent/identity").status_code == 404
        stop(knowledge)
        assert http.get(web + "/api/admin/knowledge", headers=staff).status_code >= 500
        assert http.post(identity).json() == {"ready": True}
        print("PASS 关闭知识服务不影响助手入口，管理请求不会绕回助手")
        stop(agent)
        assert http.get(catalog).json() == {"store": "isolated"}
        assert http.post(identity).status_code >= 500
        assert len(store.calls) == 4
        print("PASS 停止临时 Agent 后，商品请求仍成功，助手请求未误入商城")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("请使用默认 Python 模式运行验收")
    run()
