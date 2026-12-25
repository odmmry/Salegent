"""临时商城登录演练。只转发 GET，记录路由类别，按次让售后资格查询返回 503。"""
import json
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4


@contextmanager
def read_proxy(upstream):
    class State:
        fail = False
        paths = []

    class Proxy(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.path.startswith("/api/user/")
            State.paths.append(self.path)
            if State.fail and self.path.endswith("/options"):
                self.send_error(503)
                return
            req = urllib.request.Request(upstream+self.path, headers={"Cookie": self.headers.get("Cookie","")})
            try:
                res = urllib.request.urlopen(req, timeout=5)
            except urllib.error.HTTPError as err:
                res = err
            with res:
                self.send_response(res.code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(res.read())

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Proxy) as proxy:
        t = threading.Thread(target=proxy.serve_forever, daemon=True)
        t.start()
        try:
            yield f"http://127.0.0.1:{proxy.server_port}", State
        finally:
            proxy.shutdown()
            t.join()


def check(client, port, order, state, restart):
    def ask(text, continuation=None):
        state.paths.clear()
        data = dict(question=text, client_request_id=uuid4().hex, continuation=continuation)
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/user/agent/chat",
                                     json.dumps(data).encode(), {"Content-Type":"application/json"})
        with client.open(req, timeout=50) as res:
            row = json.load(res)
        print(row["tools"], row["stop_reason"], len(state.paths), "reads", flush=True)
        return row

    first = ask("上次买的那台电脑，帮我同时查一下物流到哪了、能不能退、有没有退款记录。")
    assert first["tools"] in (["find_purchases"], ["find_purchases", "inspect_order"])
    assert first["refund_options"]["orderId"] == order
    assert state.paths[:2] == ["/api/user/account/me", "/api/user/orders"]
    assert sorted(state.paths[2:]) == sorted(["/api/user/orders", "/api/user/refunds", f"/api/user/refunds/{order}/options"])
    assert all(p in first["answer"] for p in ("【物流】","【退货资格】","【退款进度】"))
    print("PASS 先定位本人订单，后合并三项查询", flush=True)
    state.fail = True
    second = ask(f"订单 {order}，同时查物流进度、能否退货和我的购物车。")
    assert second["stop_reason"]=="partial" and "【物流】" in second["answer"] and "【购物车】" in second["answer"]
    assert not second.get("refund_options") and not second.get("budget_offer")
    assert state.paths.count(f"/api/user/refunds/{order}/options")==1
    print("PASS 售后资格 503，其余保留，不提供未核实的申请入口", flush=True)
    state.fail = False
    restart()
    last = ask("帮我重查刚才失败的那一项", second["continuation"])
    assert last["tools"]==["retry_order_checks"] and last["refund_options"]["orderId"]==order
    assert state.paths==["/api/user/account/me", f"/api/user/refunds/{order}/options"]
    print("PASS 强制重启 Agent 后只补查一次原订单售后资格", flush=True)
