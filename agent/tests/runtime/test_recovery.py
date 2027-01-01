"""多轮中断、补查和输出纠正。验证底层调用、可见的工具和最终卡片。"""

from time import time
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import pytest

from app.infrastructure import observability as obs
from app.runtime.orchestration import run_agent_turn
from app.runtime.repair import Repairs
from app.runtime.tool_result import Stop
from app.session.store import ChatSessions
from app.tools.catalog import Shopping
from app.tools.orders import OrderTools
from tests.runtime.test_feedback import call, say, store
from tests.runtime.test_harness import OID, request, run, setup

pytestmark = pytest.mark.anyio


def names(model, n):
    return {spec["function"]["name"] for spec in model.call_args_list[n].args[1]}


async def browse(*steps):
    shop = Shopping(None, False, None, [])
    shop.read = AsyncMock(return_value=store())
    model = AsyncMock(side_effect=steps)
    result = await run_agent_turn("推荐一款笔记本", OrderTools(None), model, shopping=shop)
    shop.read.assert_awaited_once()
    return result, model


@pytest.mark.parametrize("fault", ["two_stages", "repeat"])
async def test_reuse_candidates_without_another_read(fault):
    catalog = call("catalog", display_limit=1)
    broken = [call("show_products", skus=42), say("已找到候选")] if fault == "two_stages" else [catalog]
    with patch.object(obs, "event") as events:
        result, model = await browse(catalog, *broken, call("show_products", skus=["pc"]))
    assert result["stop_reason"] == "answered" and result["products"][0]["sku"] == "pc"
    assert result["tools"] == ["catalog", "show_products"]
    assert names(model, -1) == {"show_products"}
    assert result["model_calls"] == 2 + len(broken)
    summary = [e.kwargs for e in events.call_args_list if e.args[0] == "repair_result"]
    assert len(summary) == 1 and summary[0]["outcome"] == "accepted"
    assert summary[0]["count"] == len(broken)


async def test_only_display_allowed_after_bad_card_schema():
    result, model = await browse(
        call("catalog", display_limit=1), call("show_products", skus=4), call("prepare_purchase", position=1)
    )
    assert names(model, -1) == {"show_products"}
    assert result["stop_reason"] == "invalid_call" and not result["action"]


async def test_neither_same_stage_nor_extra_budget():
    for last in ("invalid_selection", "unverified_claim"):
        repairs = Repairs(5)
        assert repairs.request("missing_cards", 1)
        if last == "unverified_claim":
            assert repairs.request("invalid_args", 2)
        assert not repairs.request(last, 3)
    assert not Repairs(4).request("invalid_args", 4)
    result, model = await browse(call("catalog", display_limit=1), say("找到了"), say("再来一次"))
    assert model.await_count == 3 and not result["action"]
    assert result["stop_reason"] == "clarify"


async def test_partial_reads_survive_interruption_restart_and_selection(tmp_path):
    ctx, shop, orders = setup()
    orders.get_fulfillment.side_effect = httpx.ReadTimeout("test")
    shop.read.return_value = Stop("timeout")
    await run(ctx, shop, orders, request("delivery", "eligibility", "refunds"))
    old = ctx.pending_reads.copy()
    assert old["parts"] == ["delivery", "refunds"] and not old["coherent"]
    await run(ctx, shop, orders, say("你好呀"), "你好")
    assert ctx.pending_reads == old
    path = tmp_path / "session.db"
    key = ChatSessions(path).commit(None, "buyer", 0, ctx, {"question": "你好"})
    _, ctx = ChatSessions(path).load(key, ["buyer"])
    orders.get_fulfillment.side_effect = None
    shop.read.return_value = []
    first = await run(ctx, shop, orders, call("retry_order_checks", parts=["delivery"]), "先只查物流")
    assert "【物流】" in first["answer"] and "仍待核实：退款进度" in first["answer"]
    assert ctx.pending_reads["parts"] == ["refunds"] and ctx.pending_reads["expires"] == old["expires"]
    assert shop.read.await_count == 1
    second = await run(ctx, shop, orders, call("retry_order_checks"), "再查剩下的")
    assert "【退款进度】" in second["answer"] and not ctx.pending_reads
    assert orders.get_fulfillment.await_count == shop.read.await_count == 2
    orders.refund_options.assert_awaited_once()


@pytest.mark.parametrize("wrong", [dict(), dict(parts=["delivery", "delivery"]), dict(parts=["cart"])])
async def test_no_extra_read_during_scope_repair(wrong):
    ctx, shop, orders = setup()
    ctx.pending_reads = dict(order_id=OID, parts=["refunds", "delivery"], expires=int(time()) + 60)
    model = AsyncMock(
        side_effect=[call("retry_order_checks", **wrong), call("retry_order_checks", parts=["delivery"])]
    )
    await run_agent_turn("只补查物流", orders, model, context=ctx, shopping=shop)
    assert names(model, 1) == {"retry_order_checks"}
    orders.get_fulfillment.assert_awaited_once()
    assert not shop.read.called and ctx.pending_reads["parts"] == ["refunds"]


async def test_no_renewal_or_lost_budget_and_expiry_at_execution():
    ctx, shop, orders = setup()
    expires = int(time()) + 120
    ctx.pending_reads = dict(order_id=OID, parts=["delivery", "eligibility"], expires=expires, extra_yuan=430)
    orders.get_fulfillment.side_effect = httpx.ReadTimeout("test")
    await run(ctx, shop, orders, call("retry_order_checks", parts=["delivery"]))
    assert ctx.pending_reads["expires"] == expires and ctx.pending_reads["extra_yuan"] == 430
    assert ctx.pending_reads["parts"] == ["delivery", "eligibility"]
    with patch("app.runtime.parallel.time", side_effect=[expires - 1, expires]):
        result = await run(ctx, shop, orders, call("retry_order_checks", parts=["delivery"]))
    assert not ctx.pending_reads and "过期" in result["answer"]
    orders.get_fulfillment.assert_awaited_once()


@pytest.mark.parametrize("error", ["login_required", "not_found"])
async def test_no_resurrection_of_skipped_items(error):
    ctx, shop, orders = setup()
    ctx.pending_reads = dict(order_id=OID, parts=["refunds", "delivery"], expires=int(time()) + 60)
    orders.get_fulfillment.return_value = {"error": error}
    result = await run(ctx, shop, orders, call("retry_order_checks", parts=["delivery"]))
    assert not ctx.pending_reads and not ctx.order_id and "仍待核实" not in result["answer"]


async def test_new_order_invalidates_pending():
    ctx, shop, orders = setup()
    ctx.pending_reads = dict(order_id=OID, parts=["delivery"], expires=int(time()) + 60)
    other = str(uuid4())
    orders.get_fulfillment.return_value.update(order_id=other)
    await run(ctx, shop, orders, call("get_fulfillment", order_id=other), "改查 " + other)
    assert ctx.order_id == other and not ctx.pending_reads


async def test_conflicts_need_complete_consistent_recheck():
    ctx, shop, orders = setup()
    orders.get_fulfillment.return_value.update(status="SHIPPING")
    await run(ctx, shop, orders, request("delivery", "eligibility"))
    assert ctx.pending_reads["coherent"]
    orders.reset_mock()
    model = AsyncMock(side_effect=[call("retry_order_checks", parts=["eligibility"]), say("需要一起复核。")])
    await run_agent_turn("只补退货资格", orders, model, context=ctx, shopping=shop)
    assert not orders.mock_calls and ctx.pending_reads["coherent"]
    orders.get_fulfillment.side_effect = httpx.ReadTimeout("test")
    both = call("retry_order_checks", parts=["eligibility", "delivery"])
    result = await run(ctx, shop, orders, both)
    assert "refund_options" not in result and ctx.pending_reads["coherent"]
    assert ctx.pending_reads["parts"] == ["delivery", "eligibility"]
    orders.get_fulfillment.side_effect = None
    orders.get_fulfillment.return_value.update(status="COMPLETED")
    final = await run(ctx, shop, orders, both)
    assert not ctx.pending_reads and final["refund_options"]["orderId"] == OID


async def test_ambiguous_catalog_provides_bounded_metadata_without_guessing():
    from app.shopping.attributes import ProductAttributes, SchemaRequest

    attrs = ProductAttributes(None)
    attrs.schemas = {
        k: dict(
            label="户外" + k,
            id=k,
            fields=[
                dict(key="name", dataType="STRING"),
                dict(key="size", dataType="NUMBER"),
                dict(key="capacity", dataType="CAPACITY"),
            ],
        )
        for k in ("x", "y")
    }
    unknown = await attrs.describe(SchemaRequest(category="户外"))
    assert unknown.code == "category_unknown" and len(unknown.facts["available"]) == 2
    assert "capacity" in unknown.facts["sortable"]["x"] and "name" not in unknown.facts["sortable"]["x"]
    for i in range(8):
        attrs.schemas[str(i)] = dict(attrs.schemas["x"], id=str(i))
    assert "sortable" not in (await attrs.describe(SchemaRequest(category="陌生品类"))).facts


async def test_deadline_during_retry_does_not_erase_previous_scope():
    import asyncio

    ctx, shop, orders = setup()
    previous = dict(order_id=OID, parts=["delivery"], expires=int(time()) + 60)
    ctx.pending_reads = previous.copy()
    started = asyncio.Event()

    async def slow(order):
        started.set()
        await asyncio.sleep(10)

    orders.get_fulfillment.side_effect = slow
    model = AsyncMock(return_value=call("retry_order_checks"))
    result = await run_agent_turn("补查刚才的物流", orders, model, context=ctx, shopping=shop, seconds=0.15)
    assert started.is_set() and result["stop_reason"] == "timeout"
    assert ctx.order_id == OID and ctx.pending_reads == previous


@pytest.mark.parametrize("name", ["find_purchases", "list_my_orders"])
@pytest.mark.parametrize("stale", [None, "帮我找上次买的", " "])
async def test_history_cannot_supply_new_order_quote(name, stale):
    ctx, shop, orders = setup()
    ctx.history = [
        {"role": "user", "content": "帮我找上次买的"},
        {"role": "assistant", "content": "已经查过。"},
    ]
    ctx.pending_reads = dict(order_id=OID, parts=["delivery"], expires=int(time()) + 60)
    args = {"day": "2026-01-02"} if name == "list_my_orders" else {}
    if stale is not None:
        args["request_quote"] = stale
    model = AsyncMock(side_effect=[call(name, **args), say("你好！")])
    with patch.object(obs, "event") as events:
        result = await run_agent_turn("你好", orders, model, context=ctx, shopping=shop)
    assert not result["tools"] and not orders.mock_calls
    assert result["answer"] == "你好！" and ctx.pending_reads["parts"] == ["delivery"]
    assert "帮我找上次买的" not in str(events.call_args_list)


async def test_new_explicit_search_replaces_checkpoint():
    ctx, shop, orders = setup()
    ctx.pending_reads = dict(order_id=OID, parts=["delivery"], expires=int(time()) + 60)
    orders.purchases = AsyncMock(return_value={"orders": []})
    model = AsyncMock(
        side_effect=[call("find_purchases", request_quote="重新找我的历史订单"), say("暂时没找到。")]
    )
    result = await run_agent_turn("请重新找我的历史订单", orders, model, context=ctx, shopping=shop)
    orders.purchases.assert_awaited_once()
    assert result["tools"] == ["find_purchases"] and not ctx.pending_reads and not ctx.order_id
