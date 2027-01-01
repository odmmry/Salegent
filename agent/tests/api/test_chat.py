"""通过统一入口重放多轮对话，检查模型实际拿到的上下文和可执行动作。"""
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from openai.types.chat import ChatCompletionMessage

from app.api import chat as chat_api
from app.main import app
from app.runtime.orchestration import run_agent_turn
from app.runtime.loop import run_readonly
from app.tools.catalog import Shopping

pytestmark = pytest.mark.anyio
URL = "/api/user/agent/chat"


def say(text):
    return ChatCompletionMessage(role="assistant", content=text)


def call(name, **args):
    return ChatCompletionMessage(role="assistant", tool_calls=[
        dict(id="act", type="function", function=dict(name=name, arguments=json.dumps(args)))
    ])


@pytest.fixture
async def chat(monkeypatch, tmp_path):
    monkeypatch.setattr(chat_api, "sessions", chat_api.ChatSessions(tmp_path / "chat.db"))
    model = AsyncMock()
    async def ask(question, orders, context, shopping):
        return await run_agent_turn(question, orders, model, context=context, shopping=shopping)
    monkeypatch.setattr(chat_api, "ask_model", ask)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client, model


async def test_free_chat(chat):
    client, model = chat
    model.side_effect = [say("你好！"), say("我是 Salegent。"), say("可以看到近期消息。")]
    key = None
    for q, expected in [("你好", "你好！"), ("你的名字", "我是 Salegent。"), ("你有上下文吗", "可以看到近期消息。")]:
        out = (await client.post(URL, json=dict(question=q, continuation=key))).json()
        assert out["answer"] == expected and not out["tools"]
        key = out["continuation"]
    messages, tools = model.call_args.args
    assert [m["content"] for m in messages[1:]] == ["你好", "你好！", "你的名字", "我是 Salegent。", "你有上下文吗"]
    assert "DONE" not in messages[0]["content"]
    assert "help" not in json.dumps(tools)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as other:
        assert (await other.post(URL, json=dict(question="你好", continuation=key))).status_code == 409


async def test_no_tool_and_empty_reply(chat):
    client, model = chat
    model.return_value = say("方便说说用途吗？")
    result = await run_readonly("选电脑", "助手", {}, model, lambda s: s)
    assert result["answer"] == "方便说说用途吗？"
    for value in ("DONE", " "):
        model.return_value = say(value)
        answer = (await client.post(URL, json={"question":"换一款"})).json()["answer"]
        assert answer.strip() and "订单号" not in answer and "DONE" not in answer


@pytest.mark.parametrize("status,cart,expected", [
    ("added", ["a"], "购物车中有此商品"), ("added", [], "结果待核实"),
    ("cancelled", [], "取消了这张"), ("check", [], "结果待核实")
])
async def test_resume_after_preview(chat, monkeypatch, status, cart, expected):
    client, model = chat
    groups = [
        dict(model=dict(id=key, name=key, category=category), variants=[
            dict(skuId=sku, totalFen=price, available=2, attributes={}) for sku in skus])
        for key, category, price, skus in [
            ("air", "laptop", 750000, ["a", "another-air"]),
            ("other", "laptop", 700000, ["b"]),
            ("new", "laptop", 720000, ["c"]),
            ("expensive", "laptop", 800001, ["d"]),
            ("mini", "desktop", 590000, ["e"])]
    ]

    async def read(self, path):
        if path == "cart":
            assert self.signed_in and status == "added"
            return dict(items=[dict(skuId=s) for s in cart])
        assert path == "product/storefront"
        return dict(groups=groups)

    monkeypatch.setattr(Shopping, "read", read)
    monkeypatch.setattr(chat_api, "verify_login", AsyncMock(side_effect=lambda token: dict(id=1 if token=="buyer" else 2, username=token)))
    model.side_effect = [
        call("catalog", display_limit=2, budget_yuan=8000), call("show_products", skus=["a", "b"], explanation="两款"),
        call("prepare_purchase", position=1), say("我是 Salegent。"),
        call("catalog", display_limit=1, alternatives=True), call("show_products", skus=["c"], explanation="新款"),
    ]
    key = None
    async def send(question, **extra):
        nonlocal key
        res = await client.post(URL, json=dict(question=question, continuation=key, **extra))
        assert res.status_code == 200
        key = res.json()["continuation"]
        return res.json()

    await send("8000 元推荐两台笔记本")
    assert (await send("第一款"))["action"] == "purchase"
    client.cookies.set("SALEGENT_ACCESS", "buyer")
    await send("你的名字", event=dict(sku="a", status=status))
    out = await send("之前的推荐，换一款")
    assert [v["sku"] for v in out["products"]] == ["c"]
    messages = model.call_args.args[0]
    assert any(expected in m["content"] for m in messages if m.get("content"))
    assert [v["sku"] for v in json.loads(messages[-1]["content"])["data"]["products"]] == ["c"]
    client.cookies.set("SALEGENT_ACCESS", "stranger")
    assert (await client.post(URL, json=dict(continuation=key, question="之前说了什么"))).status_code == 409


async def test_short_messages_survive_eight_turns_and_reset(chat):
    client, model = chat
    model.return_value = say("收到")
    key = None
    for i in range(10):
        out = await client.post(URL, json=dict(question=str(i), continuation=key))
        key = out.json()["continuation"]
    messages = model.call_args.args[0]
    assert len(messages) == 20 and messages[1]["content"] == "0"
    await client.post(URL, json=dict(question="新对话"))
    assert len(model.call_args.args[0]) == 2


async def test_long_task_with_compaction_and_recovery(chat, monkeypatch):
    client, model = chat
    history_url = "/api/user/agent/history"
    model.side_effect = [
        call("update_needs", purpose="机械专业", must="SolidWorks", prefer="轻薄",
             budget_yuan=8000, category="laptop", filters=[dict(field="ram_gb",operator="gte",value=16),dict(field="weight_g",operator="lte",value=1500)]),
        say("好的"), call("update_needs", budget_yuan=6000), say("已改预算")
    ]
    key = None

    async def send(question):
        nonlocal key
        response = await client.post(URL, json=dict(question=question, continuation=key))
        assert response.status_code == 200
        key = response.json()["continuation"]
        return response.json()

    await send("机械专业，SolidWorks，8000元，轻薄本至少16G，最多1.5kg")
    await send("改成6000")
    def reply(messages, tools):
        if not tools:
            return say("早期任务摘要")
        if messages[-1]["content"].endswith("我的购物车"):
            return call("request_login")
        return say("一些参数细节" * 50)
    model.side_effect = reply
    for i in range(16):
        await send(f"参数 {i}")
    assert (await send("我的购物车"))["action"] == "login"
    assert any(not step.args[1] for step in model.call_args_list)

    # 重建仓库模拟服务重启。浏览器历史仍可回看原文，模型只看压缩后的片段。
    monkeypatch.setattr(chat_api, "sessions", chat_api.ChatSessions(chat_api.sessions.path))
    log = await client.post(history_url, json={"continuation":key})
    assert len(log.json()["turns"]) == 19 and "8000" in log.json()["turns"][0]["question"]
    variants = [dict(skuId=sku, totalFen=price, available=1, attributes=dict(ram_gb=ram, weight_g=weight))
                for sku, price, ram, weight in [("ok",600000,16,1500), ("cost",600001,32,1200),
                                                ("heavy",599999,32,1501), ("small",599999,8,1200)]]
    monkeypatch.setattr(Shopping, "read", AsyncMock(return_value=dict(groups=[
        dict(model=dict(name="电脑",category="laptop"),variants=variants)])))
    model.side_effect = [call("catalog", display_limit=None), call("show_products", skus=["ok"], explanation="候选")]
    out = await send("继续刚才的选购")
    batch = model.call_args.args[0]
    assert "早期任务摘要" in str(batch) and "机械专业" in str(batch)
    assert "SolidWorks" in out["answer"] and "待核实" in out["answer"]
    assert [p["sku"] for p in json.loads(batch[-1]["content"])["data"]["products"]] == ["ok"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as other:
        assert (await other.post(history_url, json={"continuation":key})).status_code == 409


async def test_summary_failure_and_explicit_reset():
    from app.memory.compression import compact
    shop = Shopping(None, False, None, [])
    from app.shopping.schemas import Needs
    await shop.update_needs(Needs(budget_yuan=8000, purpose="建模", filters=[dict(field="ram_gb",operator="gte",value=16)]))
    ctx = shop.context
    for i in range(10):
        ctx.remember(f"需求{i}", dict(answer="好的" * 50, tools=[], products=[]))
    await compact(ctx, AsyncMock(side_effect=TimeoutError), limit=500)
    assert "需求0" in ctx.summary and ctx.history[-2]["content"] == "需求9"
    assert len(ctx.history) % 2 == 0
    await shop.update_needs(Needs(clear=["budget_yuan"]))
    assert shop.needs() == {"purpose":"建模","filters":[dict(field="ram_gb",operator="gte",value=16)]}
    await shop.update_needs(Needs(reset=True, category="desktop"))
    assert shop.needs() == {"category":"desktop"}


async def test_chat_commit_race_and_pagination(tmp_path):
    from app.session.store import ChatSessions, StaleSession
    from app.session.context import ChatContext
    db = ChatSessions(tmp_path / "db")
    key = None
    for i in range(31):
        key = db.commit(key, "user", i, ChatContext(), {"n":i})
    with pytest.raises(StaleSession):
        db.commit(key, "user", 30, ChatContext(), {"n":"stale"})
    first = db.transcript(key,"user")
    assert first["turns"][-1] == {"n":30}
    assert db.transcript(key,"user",first["before"])["turns"] == [{"n":0}]


async def test_preview_event_before_refresh_and_changed_budget(chat, monkeypatch):
    client, model = chat
    variants = [dict(skuId="a", totalFen=749900, available=1, attributes={"os":"Windows 11"})]
    monkeypatch.setattr(Shopping, "read", AsyncMock(return_value={"groups":[dict(
        model=dict(name="A", category="laptop"), variants=variants)]}))
    model.side_effect = [
        call("catalog", display_limit=None, budget_yuan=8000, filters=[dict(field="os",operator="starts_with",value="Windows")]),
        call("show_products", skus=["a"], explanation="候选"),
        call("prepare_purchase", position=1), call("update_needs", budget_yuan=6000),
        say("已修改"), call("prepare_purchase", position=1), say("原来的配置超过新预算，要再挑一款吗？"),
    ]
    response = await client.post(URL, json=dict(question="8000以内 Windows"))
    key = response.json()["continuation"]
    async def send(q):
        return (await client.post(URL,json=dict(question=q,continuation=key))).json()
    assert (await send("买第一个"))["preview_active"]
    event = dict(continuation=key,event=dict(sku="a",status="cancelled"))
    for recorded in [True, False]:
        r = await client.post("/api/user/agent/events", json=event)
        assert r.json()["recorded"] is recorded
    history = await client.post("/api/user/agent/history", json=dict(continuation=key))
    assert "取消" in history.json()["turns"][-1]["event"]
    await send("预算改为6000")
    assert (await send("选第一款"))["action"] is None


async def test_recall_scope_expiry_and_guest_upgrade(tmp_path, monkeypatch):
    from app.session.store import ChatSessions, StaleSession
    from app.session.context import ChatContext
    db = ChatSessions(tmp_path / "chat", ttl=60)
    key = db.commit(None, "guest", 0, ChatContext(), {"question":"SolidWorks 2025"})
    assert db.recall(key, "other", "solidworks") == []
    db.commit(key, "buyer", 1, ChatContext(), {"question":"第二条"})
    assert db.recall(key, "guest", "SolidWorks") == []
    assert db.recall(key, "buyer", "solidworks") == ["SolidWorks 2025"]
    monkeypatch.setattr("app.session.store.time.time", lambda: 10**10)
    assert db.recall(key, "buyer", "solidworks") == []
    with pytest.raises(StaleSession):
        db.load(key, ["buyer"])


async def test_budget_preserves_current_tool_pair(monkeypatch):
    from app.memory import compression as chat_memory
    old = [{"role":"user","content":"问"*500},{"role":"assistant","content":"答"*500}]
    current = [{"role":"user","content":"比较"},{"role":"assistant","tool_calls":[{"id":"tool"}]},
               {"role":"tool","tool_call_id":"tool","content":"候选"}]
    system = [{"role":"system","content":"助手"}]
    monkeypatch.setattr(chat_memory,"input_limit",lambda:500)
    assert chat_memory.fit_request(system+old+current, [], 2) == system+current
    assert chat_memory.fit_request(system+current, ["x"*4000], 0) is None


async def test_card_facts_are_from_storefront():
    from app.shopping.schemas import Selection
    from app.response.cards import product_facts
    from app.session.context import ChatContext
    selection = Selection(skus=["1","2"], focus=["weight_g", "price"], unknown=["续航"],
                          explanation="续航和口碑都很好，售价1元")
    from app.shopping.attributes import file_schemas
    cards = [dict(sku=name, name=name, category="laptop", specs=dict(weight_g=w), yuan=price, stock=1)
             for name,w,price in [("A",1240,5999), ("B",1400,4999)]]
    text = product_facts(cards, selection, ChatContext(), False,metadata=file_schemas())
    assert "160g" in text and "5,999.00" in text and "口碑" not in text and "无法核实续航" in text


async def test_same_request_concurrent_retry_and_conflicts(chat):
    import asyncio
    client, model = chat
    await client.post("/api/user/agent/identity")
    model.return_value = say("记住了")
    first = dict(question="8000 元", client_request_id="first")
    a,b = await asyncio.gather(client.post(URL,json=first), client.post(URL,json=first))
    assert a.status_code == b.status_code == 200 and a.json() == b.json()
    assert model.await_count == 1
    assert (await client.post(URL,json={**first,"question":"篡改"})).status_code == 409
    second = dict(continuation=a.json()["continuation"], question="6000 元", client_request_id="second")
    a,b = await asyncio.gather(client.post(URL,json=second), client.post(URL,json=second))
    assert a.status_code == b.status_code == 200 and a.json() == b.json()
    assert model.await_count == 2
    assert (await client.post(URL,json=first)).status_code == 409
    assert (await client.post(URL,json={**second,"client_request_id":"third"})).status_code == 200
    assert model.await_count == 3


async def test_serial_read_after_write_and_independent_sessions(chat):
    import asyncio
    client, model = chat
    model.return_value = say("开始")
    key = (await client.post(URL,json={"question":"你好"})).json()["continuation"]
    started, release = asyncio.Event(), asyncio.Event()
    async def slow(messages, tools):
        text = messages[-1]["content"]
        if text == "改预算":
            started.set()
            await release.wait()
            return say("已改到6000")
        if text == "改内存":
            assert messages[-2]["content"] == "已改到6000"
        return say("好")
    model.side_effect = slow
    async with asyncio.timeout(4):
        async with asyncio.TaskGroup() as tasks:
            a = tasks.create_task(client.post(URL,json=dict(question="改预算",continuation=key)))
            await started.wait()
            b = tasks.create_task(client.post(URL,json=dict(question="改内存",continuation=key)))
            assert (await client.post(URL,json=dict(question="独立的新会话"))).status_code == 200
            assert not b.done()
            release.set()
    assert a.result().status_code == b.result().status_code == 200


async def test_failed_inference_can_retry_same_request_id(chat):
    client, model = chat
    model.side_effect = [TimeoutError(),say("成功")]
    request = dict(question="你好",client_request_id="retry")
    assert (await client.post(URL,json=request)).status_code == 503
    assert (await client.post(URL,json=request)).json()["answer"] == "成功"
    assert model.await_count == 2


async def test_trace_explains_rejected_call_without_exposing_inputs(chat, caplog):
    import logging
    client, model = chat
    caplog.set_level(logging.INFO, logger="uvicorn.error.salegent")
    model.side_effect = [say("private-answer"), call("catalog", display_limit=None, budget_yuan="secret-argument"),
                         call("catalog", display_limit=None, budget_yuan="secret-argument")]
    first = await client.post(URL, json={"question": "private-question"})
    second = await client.post(URL, json={"continuation": first.json()["continuation"], "question": "换一款"})
    tid = second.headers["x-trace-id"]
    events = [json.loads(r.message) for r in caplog.records if r.name == "uvicorn.error.salegent" and tid in r.message]
    assert any(e["event"] == "model_input" and e["history_turns"] == 1 for e in events)
    assert [e["outcome"] for e in events if e["event"] == "output_check"] == ["retry", "failed"]
    assert any(e["event"] == "tool_rejected" and e["reason"] == "invalid_args" and e["field"] == "budget_yuan" for e in events)
    assert second.json()["tools"] == [] and second.json()["stop_reason"] == "invalid_call"
    assert any(e["event"] == "rendered" and e["source"] == "program" for e in events)
    assert "model_input" not in second.text and tid not in second.text
    for private in ("private-answer", "private-question", "secret-argument", first.json()["continuation"]):
        assert private not in caplog.text


async def test_software_source_survives_resume(chat):
    client, model = chat
    model.side_effect = [call("check_software", product="AutoCAD", year=2026, platform="macOS", feature="VBA"),
                         say("你可以先确认学校是否提供机房。")]
    response = (await client.post(URL, json=dict(question="Mac 上 AutoCAD 2026 完整版能用 VBA 吗"))).json()
    assert response["evidence"][0]["status"] == "BLOCKED"
    assert response["evidence"][0]["text"] in response["answer"] and "机房" in response["answer"]
    history = await client.post("/api/user/agent/history", json={"continuation": response["continuation"]})
    assert history.json()["turns"][0]["evidence"] == response["evidence"]


async def test_omitted_display_count_is_corrected_before_catalog_query(chat, monkeypatch):
    client, model = chat
    variants = [dict(skuId=k, totalFen=400000, available=1, attributes={}) for k in ("a","b")]
    read = AsyncMock(return_value=dict(groups=[dict(model=dict(name="A", category="laptop"), variants=variants)]))
    monkeypatch.setattr(Shopping, "read", read)
    model.side_effect = [call("catalog", category="laptop"), call("catalog", category="laptop", display_limit=1),
                         call("show_products", skus=["b","a"])]
    data = (await client.post(URL, json=dict(question="挑一台笔记本"))).json()
    assert read.await_count == 1
    assert data["model_calls"] == 3 and [card["sku"] for card in data["products"]] == ["b"]


async def test_unknown_on_the_selected_card_survives_until_preview(chat, monkeypatch):
    client, model = chat
    variants = [dict(skuId="a", totalFen=420000, available=1, attributes={})]
    monkeypatch.setattr(Shopping, "read", AsyncMock(return_value={"groups":[dict(
        model=dict(name="A", category="laptop"), variants=variants)]}))
    model.side_effect = [
        call("catalog", display_limit=None), say("直接展示文字"), call("show_products", skus=["a"], unknown=["续航"]),
        call("prepare_purchase", position=1),
    ]
    first = (await client.post(URL, json=dict(question="推荐一款，续航要好"))).json()
    assert first["products"][0]["sku"] == "a"
    preview = (await client.post(URL, json=dict(question="就这台", continuation=first["continuation"]))).json()
    assert preview["warning"] == "仍待核实：续航"


@pytest.mark.parametrize("page_open", [False, True])
async def test_price_check_preserves_recommendation_slots_and_warnings(chat, monkeypatch, page_open):
    """查另一台库存或打开详情页均不能将原第一款替换掉。"""
    client, model = chat
    catalog = dict(groups=[dict(model=dict(id=key, name=key, category="laptop"), variants=[
        dict(skuId=key, totalFen=500000, available=2, attributes={})]) for key in ("B", "A")])
    monkeypatch.setattr(Shopping, "read", AsyncMock(return_value=catalog))
    model.side_effect = [
        call("catalog", display_limit=2), call("show_products", skus=["A", "B"], unknown=["续航"]),
        call("catalog", inspect_only=True, display_limit=1), call("show_products", skus=["B"], focus=["stock"]),
        call("prepare_purchase", position=1),
    ]
    key = None
    for question in ("给我推荐两款，重视续航", "只查第二款库存"):
        response = (await client.post(URL, json=dict(question=question, continuation=key))).json()
        key = response["continuation"]
    assert [c["sku"] for c in response["products"]] == ["B"]
    catalog["groups"][1]["variants"][0]["totalFen"] = 510000
    page = dict(kind="product", sku="B") if page_open else None
    result = (await client.post(URL, json=dict(question="我要原来推荐的第一款", continuation=key, page=page))).json()
    assert result["action"] == "purchase"
    assert result["products"][0]["sku"] == "A" and result["products"][0]["yuan"] == 5100
    assert "续航" in result["warning"] and "5,000" in result["warning"]


async def test_guide_version_supplied_in_own_turn_then_follow_up(chat):
    """用户只补版本也要核对上一轮主题，下一轮换主题不能丢版本。"""
    client, model = chat
    model.side_effect = [
        say("你用的是哪个版本？"),
        call("search_guide", product="Inventor", release="2026", query="安装空间"),
        call("cite_guide", ids=["inv_storage"]),
        call("search_guide", product="Inventor", release="2026", query="最低显存"),
        call("cite_guide", ids=["inv_gpu"]),
    ]
    key = None
    for q, expected in [("Inventor 安装要多少硬盘空间？", None), ("2026", "inv_storage"), ("那显存呢？", "inv_gpu")]:
        result = (await client.post(URL, json=dict(question=q, continuation=key))).json()
        key = result["continuation"]
        if expected:
            assert [x["id"] for x in result.get("evidence", [])] == [expected]


async def test_refresh_preview_binds_session_revision_and_sku_without_model(chat, monkeypatch):
    client, model = chat
    group = dict(model=dict(id="m", name="A", category="laptop", contentVersion=1),
                 variants=[dict(skuId="a", totalFen=420000, available=1, attributes={"ram_gb":"32"})])
    read = AsyncMock(return_value={"groups":[group]})
    monkeypatch.setattr(Shopping, "read", read)
    model.side_effect = [call("catalog", display_limit=1), call("show_products", skus=["a"]),
                         call("prepare_purchase", position=1)]
    first = (await client.post(URL, json=dict(question="挑一款笔记本"))).json()
    preview = (await client.post(URL, json=dict(question="买第一款", continuation=first["continuation"]))).json()
    assert preview["action"] == "purchase"
    body = dict(question="重新核对", continuation=preview["continuation"],
                expected_revision=preview["revision"], refresh_preview="a")
    before = read.await_count
    for change, code in [({"expected_revision":None}, 422), ({"expected_revision":1}, 409),
                         ({"refresh_preview":"b"}, 412), ({"page":dict(kind="product",sku="b")}, 422),
                         ({"event":dict(sku="a",status="added")}, 422)]:
        res = await client.post(URL, json={**body, **change})
        assert res.status_code == code, res.text
    assert read.await_count == before
    group["model"]["contentVersion"] = 2
    group["variants"][0]["attributes"]["ram_gb"] = "16"
    body["client_request_id"] = "preview-refresh-1"
    updated = (await client.post(URL, json=body)).json()
    assert "32" in updated["warning"] and "16" in updated["warning"]
    assert updated["model_calls"] == 0 and updated["products"][0]["content_version"] == 2
    assert updated["products"][0]["sku"] == "a" and updated["preview_active"]
    before = read.await_count
    assert (await client.post(URL, json=body)).json() == updated
    assert read.await_count == before
    # 再次核对以最新预览为基准，不能重复提示上一次的变化。
    group["model"]["contentVersion"] = 3
    group["variants"][0]["attributes"]["ram_gb"] = "8"
    body.update(client_request_id="preview-refresh-2", expected_revision=updated["revision"])
    fresh = (await client.post(URL, json=body)).json()
    assert "32" not in fresh["warning"] and "16" in fresh["warning"] and "8" in fresh["warning"]
    assert model.await_count == 3


@pytest.mark.parametrize("issue", ["below_requirement","out_of_stock","missing_version","delisted"])
async def test_recheck_never_substitutes_another_sku_or_relaxes_needs(chat, monkeypatch, issue):
    client, model = chat
    variant = dict(skuId="chosen", totalFen=420000, available=1, attributes={"ram_gb":"32"})
    group = dict(model=dict(name="A", category="laptop", contentVersion=1),
                 variants=[variant, dict(variant,skuId="other")])
    monkeypatch.setattr(Shopping, "read", AsyncMock(return_value={"groups":[group]}))
    model.side_effect = [
        call("catalog", category="laptop", display_limit=1, filters=[dict(field="ram_gb",operator="gte",value=32)]),
        call("show_products", skus=["chosen"]), call("prepare_purchase", position=1)]
    first = (await client.post(URL, json=dict(question="内存至少 32 GB 的笔记本，推荐一款"))).json()
    preview = (await client.post(URL, json=dict(question="买第一款", continuation=first["continuation"]))).json()
    assert preview["action"] == "purchase" and preview["preview_fields"] == ["ram_gb"]
    group["model"]["contentVersion"] = 2
    if issue == "below_requirement": variant["attributes"] = {"ram_gb":"16"}
    if issue == "out_of_stock": variant["available"] = 0
    if issue == "missing_version": group["model"].pop("contentVersion")
    if issue == "delisted": group["variants"].remove(variant)
    res = await client.post(URL, json=dict(question="核对", continuation=preview["continuation"],
                            expected_revision=preview["revision"], refresh_preview="chosen"))
    assert res.status_code == 412 and "products" not in res.json(), res.text
    assert model.await_count == 3
