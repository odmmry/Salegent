"""用独立知识服务、入库 Worker 和临时 SQLite 验证管理页面，复用开发环境的 Java 登录。"""
from pathlib import Path
import asyncio
import json
import sys
from uuid import UUID
import os
import socket
import subprocess
import tempfile
import time
import urllib.request

root = Path(__file__).resolve().parents[2]
async def check_offline(address, token, order_id):
    """停掉真实知识进程，使用同一组 Agent 工具查询临时 Java 商城。"""
    sys.path.insert(0, str(root/"agent"))
    os.environ["SALEGENT_KNOWLEDGE_URL"] = address
    import httpx
    from app.api.chat import verify_login
    from app.tools.orders import OrderTools
    from app.tools.catalog import Shopping
    from app.rag.consult import Consultation, GuideRequest

    guide = Consultation("Inventor 2026 安装要多少硬盘空间？", [])
    result = await guide.search(GuideRequest(product="Inventor", release="2026", query="硬盘空间"))
    assert result.code == "guide_unavailable" and not guide.offered
    assert "app.knowledge.snapshot" not in sys.modules and "onnxruntime" not in sys.modules
    assert await verify_login(token)
    order = await OrderTools(token).get_fulfillment(UUID(order_id))
    assert order.get("order_id") == order_id
    async with httpx.AsyncClient(base_url=os.environ["SALEGENT_STORE_URL"], trust_env=False) as http:
        catalog = await Shopping(http, True, None, []).read("product/storefront")
        stock = next(v["available"] for g in catalog["groups"] for v in g["variants"] if v["skuId"] == "SP-AIR13-1")
        assert isinstance(stock, int) and stock >= 0
    print("停服隔离通过：知识检索明确不可用，用户认证、本人订单与商品库存查询成功")


buyer = json.load(sys.stdin) if os.getenv("SALEGENT_KNOWLEDGE_TEST") == "1" else None
with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp)/"guides.sqlite3"
    env = dict(os.environ, SALEGENT_GUIDE_DB=str(path))
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        port = str(s.getsockname()[1])
    address = "http://127.0.0.1:"+port
    env["SALEGENT_KNOWLEDGE_URL"] = address
    live = env.get("SALEGENT_KB_LIVE") == "1"
    children = []
    try:
        def start(args):
            children.append(subprocess.Popen([".venv/bin/python", *args], cwd=root/"agent", env=env))
        start(["-m", "uvicorn", "app.knowledge.main:app", "--port", port])
        start(["-m", "app.knowledge.worker"])
        if live:
            with socket.socket() as s:
                s.bind(("127.0.0.1",0))
                agent_port = s.getsockname()[1]
            env["KNOWLEDGE_TEST_AGENT"] = f"http://127.0.0.1:{agent_port}"
            boot = ("import uvicorn; from app.api import chat as chat_api; from app.main import app; "
                    f"chat_api.sessions=chat_api.ChatSessions({str(Path(tmp)/'chat.sqlite3')!r}); "
                    f"uvicorn.run(app,host='127.0.0.1',port={agent_port})")
            start(["-c", boot])
        for _ in range(50):
            if any(c.poll() is not None for c in children):
                raise RuntimeError("验收进程提前退出")
            try:
                if (path.exists() and urllib.request.urlopen(address+"/health", timeout=1).status == 200
                        and (not live or urllib.request.urlopen(env["KNOWLEDGE_TEST_AGENT"]+"/health", timeout=1).status == 200)):
                    break
            except OSError:
                pass
            time.sleep(.2)
        else:
            raise RuntimeError("临时服务未启动")
        subprocess.run(["node","scripts/browser/check-knowledge.cjs"],cwd=root,check=True,
                       env=dict(env,KNOWLEDGE_TEST=address))
        if buyer:
            children[0].terminate()
            children[0].wait(timeout=10)
            asyncio.run(check_offline(address, *buyer))
    finally:
        for c in children:
            c.terminate()
            c.wait(timeout=10)
