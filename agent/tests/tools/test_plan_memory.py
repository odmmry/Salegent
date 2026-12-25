"""长期选购方案按需读取、临时覆盖、确认边界和并发失效。测试不需要外网或 Java。"""
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from app.api import chat as chat_api
from app.memory import saved_plan
from app.session.store import ChatSessions
from app.main import app
from app.session.context import ChatContext
from app.runtime.orchestration import run_agent_turn
from app.tools.catalog import Shopping
from tests.runtime.test_feedback import call, say, store

pytestmark = pytest.mark.anyio
CHAT = "/api/user/agent/chat"
PLAN = "/api/user/agent/plan"
BASE = dict(budget_yuan=8800, filters=[dict(field="ram_gb",operator="gte",value=16),dict(field="os",operator="starts_with",value="Windows")], category="laptop")
USER = {"id": 71, "username": "user_a"}
OWNER = chat_api.owner_key(USER)


@pytest.fixture
async def env(tmp_path, monkeypatch):
    db = ChatSessions(tmp_path/"history.sqlite")
    model = AsyncMock()
    identity = AsyncMock(return_value=USER)
    catalog = AsyncMock(return_value=store())

    async def ask(question, orders, context, shopping):
        return await run_agent_turn(question, orders, model, context=context, shopping=shopping)

    monkeypatch.setattr(chat_api, "sessions", db)
    monkeypatch.setattr(chat_api, "verify_login", identity)
    monkeypatch.setattr(Shopping, "read", catalog)
    monkeypatch.setattr(chat_api, "ask_model", ask)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://store") as client:
        client.cookies.set("SALEGENT_ACCESS","signed")
        yield client, db, identity, model, catalog


def saved(db, conditions=BASE):
    return saved_plan.update(db, OWNER, operation="save", conditions=conditions)


def action(which):
    return call("selection_memory", action=which)


async def test_unrelated_turn_loads_neither_plan_nor_old_conversation(env, monkeypatch):
    client, db, _, model, _ = env
    saved(db)
    db.commit(None, "chat:signed", 0, ChatContext(summary="私密旧任务"), dict(question="旧的秘密"))
    def reject(*args, **kwargs):
        pytest.fail("普通对话不允许读取 plans 表")
    monkeypatch.setattr(saved_plan, "update", reject)
    model.return_value = say("你好！")
    row = (await client.post(CHAT, json=dict(question="你好"))).json()
    assert not row.get("plan_memory") and not row.get("savable")
    messages, tools = model.call_args.args
    assert "selection_memory" in str(tools)
    assert all(value not in str(messages) for value in ("私密旧任务", "旧的秘密", "8800"))


@pytest.mark.parametrize("attack", [action("view"), call("catalog", saved_plan_reference="按已保存", display_limit=1)])
async def test_guest_does_not_get_memory_capabilities(env, attack):
    client, db, identity, model, catalog = env
    saved(db)
    client.cookies.clear()
    model.return_value = attack
    row = (await client.post(CHAT, json=dict(question="看看别人的方案"))).json()
    assert not row.get("plan_memory") and not row.get("savable")
    assert "selection_memory" not in str(model.call_args.args[1])
    assert "saved_plan_reference" not in str(model.call_args.args[1])
    identity.assert_not_awaited()
    catalog.assert_not_awaited()


async def test_wrong_account_and_payload_cannot_select_owner(env):
    client, db, identity, model, _ = env
    saved(db)
    identity.return_value = {"id": 72, "username": "user_b"}
    model.side_effect = [action("view"), call("selection_memory",action="view",owner=OWNER)]
    for reason in ("empty", "invalid_call"):
        row = (await client.post(CHAT, json=dict(question="查看已保存的方案"))).json()
        assert row["stop_reason"] == reason and "8800" not in str(row)


async def test_view_is_not_apply_and_receipt_dies_with_plan(env):
    client, db, identity, model, _ = env
    plan = saved(db)
    model.return_value = action("view")
    params = dict(question="保存了什么",client_request_id=uuid4().hex)
    row = (await client.post(CHAT,json=params)).json()
    assert row["plan_memory"]["conditions"] == BASE and not row.get("savable")
    ctx = db.load(row["continuation"],["account:"+OWNER])[1]
    assert not ctx.budget and not ctx.requirements and "8800" not in str(ctx.history)
    assert (await client.post(CHAT,json=params)).json() == row
    assert identity.await_count == 2
    saved_plan.update(db, OWNER, operation="delete", version=plan["version"])
    res = await client.post(CHAT,json=params)
    assert res.status_code == 412 and "8800" not in res.text and model.await_count == 1


@pytest.mark.parametrize("mutation", ["delete", "overwrite", "expire"])
async def test_revision_checked_inside_turn_commit(env, mutation):
    client, db, _, model, catalog = env
    plan = saved(db)
    async def competing_change(path):
        if mutation == "expire":
            with db.connection() as c:
                c.execute("UPDATE plans SET expires=1")
        else:
            saved_plan.update(db, OWNER, operation="delete" if mutation=="delete" else "save",
                              version=plan["version"], conditions=dict(BASE,budget_yuan=5999))
        return store()
    catalog.side_effect = competing_change
    model.side_effect = [call("catalog", display_limit=1, saved_plan_reference="按已保存"), call("show_products", skus=["pc"])]
    res = await client.post(CHAT,json=dict(question="按已保存方案推荐",client_request_id=uuid4().hex))
    assert res.status_code == 412 and "8800" not in res.text
    with db.connection() as c:
        for table in ("chats", "turns", "receipts"):
            assert c.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0


async def test_merge_clears_stale_cards_and_retains_current_explicit_changes(env):
    client, db, _, model, catalog = env
    plan = saved(db, dict(BASE, excluded_skus=["old"]))
    ctx = ChatContext(category="desktop", budget=900, previews=["small"], recent=["small"],
                      seen=["other"], cards=[{"name":"旧商品"}], requirements={"purpose":"旧用途"})
    key=db.commit(None,"chat:signed",0,ctx,dict(question="旧任务"))
    model.side_effect = [call("catalog",display_limit=1,saved_plan_reference="按已保存",budget_yuan=8000,remove_filters=["os"]),
                         call("show_products",skus=["mac"])]
    row=(await client.post(CHAT,json=dict(question="按已保存的来，这次8000，系统不限", continuation=key))).json()
    assert set(row["plan_memory"]["changed"])=={"filters","budget_yuan"}
    assert "filters" in row["plan_memory"]["changed"] and row["plan_memory"]["conditions"]["filters"]==BASE["filters"][:1]
    assert row["products"][0]["sku"]=="mac"
    assert catalog.await_count==1 and saved_plan.update(db,OWNER)==plan
    ctx=db.load(key, ["account:"+OWNER])[1]
    assert ctx.category=="laptop" and ctx.budget==8000 and ctx.requirements=={"filters":[dict(field="ram_gb",operator="gte",value=16)]}
    assert not ctx.previews and ctx.excluded_skus==["old"] and ctx.recent==["mac"]


@pytest.mark.parametrize("kwargs", [dict(category="desktop"),dict(inspect_only=True)])
async def test_incompatible_request_never_replaces_working_task(env,kwargs):
    client, db, _, model, catalog = env
    saved(db)
    key=db.commit(None, "chat:signed", 0, ChatContext(budget=5500), dict(question="5500"))
    model.return_value=call("catalog", display_limit=1, saved_plan_reference="按已保存", **kwargs)
    row=(await client.post(CHAT,json=dict(question="按已保存的跨品类", continuation=key))).json()
    assert row["stop_reason"]=="clarify" and db.load(key,["account:"+OWNER])[1].budget==5500
    catalog.assert_not_awaited()


async def test_cannot_restore_stale_price_or_stock(env):
    client, db, _, model, catalog = env
    saved(db)
    catalog.return_value=store(stock=0)
    model.side_effect=[call("catalog",display_limit=1,saved_plan_reference="按已保存"), say("没有在售配置。")]
    row=(await client.post(CHAT,json=dict(question="按已保存方案重新查"))).json()
    assert not row["products"] and row["plan_memory"]["operation"]=="apply"
    catalog.assert_awaited_once_with("product/storefront")


async def test_forget_and_save_require_separate_versioned_confirmation(env):
    client, db, _, model, _ = env
    old=saved(db)
    key=db.commit(None,"chat:signed",0,ChatContext(budget=6000),dict(question="6000"))
    model.side_effect=[action("forget"),action("save")]
    for q in ("忘掉旧方案","改为存这一次"):
        row=(await client.post(CHAT,json=dict(question=q,continuation=key))).json()
        assert saved_plan.update(db, OWNER)==old
    payload=dict(operation="save",continuation=key,version=old["version"],snapshot=row["savable"]["snapshot"])
    new=(await client.post(PLAN,json=payload)).json()
    assert new["conditions"]==dict(budget_yuan=6000)
    assert (await client.post(PLAN,json=dict(operation="delete",version=old["version"]))).status_code==409
    assert saved_plan.update(db, OWNER)==new


@pytest.mark.parametrize("quote", ["按我保存的方案", "预算改为"])
async def test_old_instruction_does_not_block_current_task(env, monkeypatch, quote):
    client, db, _, model, catalog = env
    ctx = ChatContext(budget=6999, category="laptop", summary="按我保存的方案")
    key = db.commit(None, "chat:signed", 0, ctx, dict(question="按我保存的方案"))
    if quote == "按我保存的方案":
        def reject(*args, **kwargs):
            pytest.fail("引用上一轮原话不应读取存档")
        monkeypatch.setattr(saved_plan,"update",reject)
    model.side_effect = [call("catalog",display_limit=1,saved_plan_reference=quote),
                         call("catalog",display_limit=1,budget_yuan=8000),
                         call("show_products",skus=["pc"])]
    r = (await client.post(CHAT,json=dict(question="预算改为8000，推荐一台",continuation=key))).json()
    assert r["products"][0]["sku"]=="pc" and r["savable"]["conditions"]["budget_yuan"]==8000
    assert not r.get("plan_memory")
    catalog.assert_awaited_once_with("product/storefront")


async def test_priority_needs_confirmation_then_cross_login_restore_and_temporary_override(env):
    from tests.shopping.test_adjustments import NEEDS, group
    client, db, identity, model, catalog = env
    catalog.return_value = dict(groups=[group("heavy",weight=1600),group("price",890000)])
    model.side_effect = [
        call("catalog",display_limit=1,**NEEDS,priority="weight_g",priority_quote="优先保重量"),
        say("请看看这两个方案。"),
        call("catalog",display_limit=1),say("要试试第一套方案吗？"),
        call("catalog",display_limit=1,saved_plan_reference="按保存方案",priority="budget_yuan",priority_quote="优先保预算"),
        say("这次按预算优先，看看这样的安排可以吗？")]
    row=(await client.post(CHAT,json=dict(question="推荐一台，优先保重量"))).json()
    assert row["adjustments"][0]["field"]=="budget_yuan"
    assert saved_plan.update(db,OWNER) is None
    snapshot=row["savable"]["snapshot"]
    plan=(await client.post(PLAN,json=dict(operation="save",snapshot=snapshot,continuation=row["continuation"]))).json()
    assert plan["conditions"]==dict(NEEDS,priority="weight_g")
    client.cookies.set("SALEGENT_ACCESS","new-token")
    restored=(await client.post(CHAT,json=dict(question="继续选购",plan_version=plan["version"]))).json()
    assert restored["adjustments"][0]["field"]=="budget_yuan"
    assert "保留重量上限" in restored["adjustments"][0]["ranking_note"]
    temp=(await client.post(CHAT,json=dict(question="按保存方案，这次优先保预算"))).json()
    assert temp["adjustments"][0]["field"]=="weight_g"
    assert "priority" in temp["plan_memory"]["changed"]
    assert temp["savable"]["snapshot"]!=snapshot
    assert saved_plan.update(db,OWNER)==plan
    identity.return_value=dict(id=72,username="user_b")
    assert (await client.post(PLAN,json={})).json() is None
    assert (await client.post(CHAT,json=dict(question="继续",plan_version=plan["version"]))).status_code==412


async def test_ordered_priorities_are_versioned_and_temporary_reverse_cannot_overwrite_them(env):
    from tests.shopping.test_adjustments import NEEDS, group
    client, db, _, model, catalog = env
    catalog.return_value = dict(groups=[group("heavy",weight=1600),group("price",890000)])
    order = ["budget_yuan","weight_g"]
    model.side_effect = [
        call("catalog",display_limit=1,**NEEDS,priority=order,priority_quote="先保预算，再保重量"),
        say("请看看这两套方案。"),
        call("catalog",display_limit=1),say("要试试第一套吗？"),
        call("catalog",display_limit=1,priority=order[::-1],priority_quote="把顺序反过来"),
        say("再看看这次的取舍。")]
    row=(await client.post(CHAT,json=dict(question="先保预算，再保重量"))).json()
    assert row["savable"]["conditions"]==dict(NEEDS,priority=order)
    submittal=dict(operation="save",snapshot=row["savable"]["snapshot"],continuation=row["continuation"])
    plan=(await client.post(PLAN,json=submittal)).json()
    client.cookies.set("SALEGENT_ACCESS","second-login")
    restored=(await client.post(CHAT,json=dict(question="继续选购",plan_version=plan["version"]))).json()
    assert restored["adjustments"][0]["priority"]==order
    assert restored["adjustments"][0]["field"]=="weight_g"
    key=restored["continuation"]
    temp=(await client.post(CHAT,json=dict(question="把顺序反过来",continuation=key))).json()
    assert temp["adjustments"][0]["field"]=="budget_yuan"
    assert temp["savable"]["conditions"]==dict(NEEDS,priority=order[::-1])
    assert temp["savable"]["snapshot"]!=row["savable"]["snapshot"]
    stale=dict(submittal,continuation=key,version=plan["version"])
    assert (await client.post(PLAN,json=stale)).status_code==409
    assert saved_plan.update(db,OWNER)==plan
