"""本地浏览器回放。沿用商城商品接口和完整 Agent，仅用模拟 HTTP 代替付费模型。"""
import csv
import json
import logging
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
sys.path[:0] = [str(ROOT/"agent"), str(ROOT/"monitoring"), str(ROOT/"evaluation/dialogue")]
conversations = sys.argv[1:] == ["--conversations"]
shared = sys.argv[1:] == ["--shared"]
continuity = sys.argv[1:] == ["--continuity"]
if shared:
    pool = os.environ.get("TEST_PROJECT", "")
    if (not pool.startswith("salegent-balance-") or os.getenv("SALEGENT_MODEL_POOL") != pool
            or os.getenv("SALEGENT_REDIS_PORT", "16379") == "16379"):
        raise SystemExit("请通过 scripts/checks/check-model-balance --browser 使用临时 Redis")
os.environ.update(OPENAI_API_KEY="offline", OPENAI_MODEL_ID="offline",
                  OPENAI_BASE_URL="http://127.0.0.1:1/v1", SALEGENT_REDIS_ENABLED="true" if shared else "false")
from app.api import chat as chat_api
from app.main import app
from trace_view import recent


def call(name, **args):
    return dict(role="assistant",tool_calls=[dict(id="call1",type="function",
        function=dict(name=name,arguments=json.dumps(args,ensure_ascii=False)))])


def script():
    yield None  # 首次提问失败
    yield dict(role="assistant",content="现在可以继续选购了。")
    base=dict(display_limit=1,category="laptop",budget_yuan=8000)
    def conditions(ram,weight):
        return [dict(field="ssd_label",operator="gte",value=1000),dict(field="os",operator="starts_with",value="Windows"),
                dict(field="ram_gb",operator="gte",value=ram),dict(field="weight_g",operator="lte",value=weight)]
    yield call("catalog",**base,filters=conditions(16,1500))
    yield dict(role="assistant",content="哪种调整更合适？")
    yield None  # 用户点击调整方案时故障，不应丢失原选项编号
    yield call("catalog",display_limit=1)
    yield call("show_products",skus=["SP-F16-2"])
    yield call("prepare_purchase",position=1)
    yield call("catalog",**base,filters=conditions(32,1400))
    yield dict(role="assistant",content="想先保留什么条件？")
    yield call("catalog",display_limit=1,priority="weight_g",priority_quote="优先保留重量上限")
    yield dict(role="assistant",content="请看看这些方案的取舍。")
    yield call("catalog",display_limit=1,priority=["budget_yuan","weight_g"],priority_quote="先保预算，再保重量")
    yield dict(role="assistant",content="可以接受第一套的调整吗？")
    yield call("catalog",display_limit=1)
    yield call("show_products",skus=["SP-HP2-1"])
    yield call("prepare_purchase",position=1)

    if not shared:
        yield call("catalog", display_limit=2, category="laptop", budget_yuan=8000)
        yield call("show_products", skus=["SP-F16-2", "SP-HP2-1"], unknown=["续航"])
        yield call("catalog", display_limit=1, inspect_only=True)
        yield call("show_products", skus=["SP-HP2-1"], focus=["stock"])
        yield dict(role="assistant", content="请确认使用哪个版本？")
        yield call("search_guide", product="Inventor", release="2026", query="安装需要的硬盘空间")
        yield call("cite_guide", ids=["inv_storage"])
        yield call("search_guide", product="Inventor", release="2026", query="显存要求")
        yield call("cite_guide", ids=["inv_gpu"])
        yield call("prepare_purchase", source="recommendation", position=1)


def followup_script():
    # 脚本负责模拟上游决策，是否选对商品和出处由独立的评测器判断。
    def compare():
        yield call("catalog", display_limit=2, budget_yuan=8000, category="laptop")
        yield call("show_products", skus=["SP-F16-2","SP-HP2-1"])
        yield call("catalog", display_limit=1, inspect_only=True)
        yield call("show_products", skus=["SP-HP2-1"], focus=["stock"])

    def cite(product, release, query, key):
        yield call("search_guide", product=product, release=release, query=query)
        yield call("cite_guide", ids=[key])

    for source in ["recommendation", "inspection"]:
        yield from compare()
        yield call("prepare_purchase", source=source, position=1)
    yield dict(role="assistant", content="请确认使用哪个版本？")
    yield from cite("Inventor","2026","安装空间","inv_storage")
    yield from cite("Inventor","2026","显存","inv_gpu")
    for platform in ("win","mac"):
        yield from cite("UE","5.6","Nanite 要求", "ue_"+platform+"_nanite")
    yield from compare()
    yield from cite("Inventor","2026","安装空间","inv_storage")
    yield call("prepare_purchase", position=1)


# 选项回放按 catalog-v1 编写。扩容后的其他 SKU 可能使“原条件无结果”场景失效。
if not conversations and not continuity:
    with (ROOT / "samples/catalog-v1/catalog.csv").open() as source:
        original_skus = {row["sku_id"] for row in csv.DictReader(source)}
    read = chat_api.Shopping.read

    async def baseline(shop, path):
        data = await read(shop, path)
        if path == "product/storefront" and isinstance(data, dict):
            for group in data["groups"]:
                group["variants"] = [v for v in group["variants"] if v["skuId"] in original_skus]
            data["groups"] = [g for g in data["groups"] if g["variants"]]
        return data

    os.environ["SALEGENT_BOUNDED_CATALOG"] = "false"
    chat_api.Shopping.read = baseline

replies=followup_script() if continuity else script()
if conversations:
    async def test_identity(token):
        assert token == "fixture"
        return {"id":93, "username":"测试顾客"}
    chat_api.verify_login = test_identity
    replies = iter([dict(role="assistant",content="好的。") for _ in range(3)])


def upstream(req):
    payload=json.loads(req.content)
    msg=next(replies)
    if msg is None:
        return httpx.Response(402,json={"error":{"code":"insufficient_balance_error","message":"sensitive"}})
    for action in msg.get("tool_calls",[]):
        assert action["function"]["name"] in {t["function"]["name"] for t in payload["tools"]}
    if payload.get("stream"):
        for i, action in enumerate(msg.get("tool_calls", [])):
            action["index"] = i
        choice = dict(index=0, delta=msg, finish_reason="tool_calls" if "tool_calls" in msg else "stop")
        chunk = dict(id="offline",object="chat.completion.chunk",created=1,model="offline",choices=[choice])
        return httpx.Response(200, headers={"content-type":"text/event-stream"},
                              content="data: "+json.dumps(chunk)+"\n\ndata: [DONE]\n\n")
    choice=dict(index=0,message=msg,finish_reason="tool_calls" if "tool_calls" in msg else "stop")
    return httpx.Response(200,json=dict(id="offline",object="chat.completion",created=1,model="offline",choices=[choice]))


with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock:
    log=Path(tmp)/"trace.log"
    if shared:
        assert isinstance(chat_api.balance, chat_api.SharedBalanceGuard)
    chat_api.balance.cooldown = 2
    chat_api.sessions=chat_api.ChatSessions(Path(tmp)/"chat.sqlite3")
    chat_api.AsyncOpenAI=lambda **kw: AsyncOpenAI(**kw,http_client=httpx.AsyncClient(transport=httpx.MockTransport(upstream)))
    chat_api.obs.logger.addHandler(logging.FileHandler(log))
    chat_api.obs.logger.setLevel(logging.INFO)

    if continuity:
        from app.infrastructure.service_urls import STORE_URL

        @app.get("/api/user/product/storefront")
        async def catalog():
            async with httpx.AsyncClient(base_url=STORE_URL, trust_env=False) as http:
                return (await http.get("/api/user/product/storefront")).raise_for_status().json()

    @app.get("/traces/{tid}")
    def trace(tid:str):
        return next((r for r in recent(log) if r["id"]==tid),None)

    sock.bind(("127.0.0.1",0))
    address=f"http://127.0.0.1:{sock.getsockname()[1]}"
    server=uvicorn.Server(uvicorn.Config(app,log_config=None,access_log=False))
    worker=threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True)
    worker.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(.05)
        assert server.started, "临时服务未启动"
        if continuity:
            import eval_chat
            eval_chat.URL = address
            for name, turns in eval_chat.SUITES["continuity"].items():
                result = eval_chat.run_case(name, turns)
                print(name, result["status"], len(result["turns"]), flush=True)
                if result["status"] != "pass":
                    raise AssertionError((result.get("error"), [r.get("issues") for r in result["turns"]]))
        else:
            subprocess.run(["node","scripts/browser/check-conversations.cjs" if conversations else "scripts/browser/check-adjustments.cjs"],cwd=ROOT,check=True,timeout=90,
                           env=dict(os.environ,ADJUSTMENTS_REPLAY=address,TEST_FOLLOWUP="0" if shared else "1"))
        assert not list(replies) and "sensitive" not in log.read_text()
        if shared:
            events = [json.loads(line) for line in log.read_text().splitlines() if line.startswith("{")]
            assert not any(e["event"] == "model_coordination" for e in events)
            assert sum(e["event"] == "model_availability" and e.get("outcome") == "recovered"
                       for e in events) == 2
            print("PASS 浏览器两次模型故障恢复均经过共享保护，未降级")
    finally:
        server.should_exit=True
        worker.join(timeout=5)
