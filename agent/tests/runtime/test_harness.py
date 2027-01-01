"""从模型协议、读接口、会话恢复和调用预算四个边界验证运行时。"""
import asyncio
import json
from time import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from openai import APIConnectionError

from app.memory.compression import TurnBudget, BudgetExceeded, estimate
from app.session.store import ChatSessions, StaleSession
from app.model.client import infer
from app.session.context import ChatContext
from app.runtime.orchestration import run_agent_turn
from app.runtime.parallel import InspectOrder, execute
from app.runtime.loop import compact_schema
from app.tools.catalog import Shopping
from app.runtime.tool_result import Stop
from tests.api.test_journey import OID, mock_orders, original
from tests.runtime.test_feedback import call, say

pytestmark = pytest.mark.anyio


def setup():
    ctx = ChatContext(order_id=OID)
    shop = Shopping(None, True, None, [])
    shop.read = AsyncMock(return_value={"items": [], "totalFen": 0})
    orders = mock_orders()
    orders.get_fulfillment.return_value = dict(order_id=OID, status="COMPLETED", events=[])
    return ctx, shop, orders


def request(*parts):
    return call("inspect_order", order_id=OID, parts=list(parts))


async def run(ctx, shop, orders, msg, question="查物流和退货资格"):
    return await run_agent_turn(question, orders, AsyncMock(return_value=msg), context=ctx, shopping=shop)


async def test_independent_reads_overlap_and_render_in_request_order():
    ctx, shop, orders = setup()
    all_started = asyncio.Barrier(4)

    async def read(path):
        await asyncio.wait_for(all_started.wait(), 1)
        return [{"orderId":str(uuid4()), "status":"REVIEW","amountFen":998800,"skuId":None}] if path=="refunds" else {"items":[], "totalFen":0}

    async def options(_):
        await asyncio.wait_for(all_started.wait(), 1)
        return dict(options=original())

    async def shipping(_):
        await asyncio.wait_for(all_started.wait(), 1)
        await asyncio.sleep(0.01)
        return orders.get_fulfillment.return_value

    orders.refund_options.side_effect = options
    orders.get_fulfillment.side_effect = shipping
    shop.read.side_effect = read
    result = await run(ctx,shop,orders,request("delivery","refunds","cart","eligibility"))
    text = result["answer"]
    assert text.index("【物流】") < text.index("【退款进度】") < text.index("【购物车】") < text.index("【退货资格】")
    assert result["action"] == "refund" and "暂无退款记录" in text and "待审核" not in text
    assert not ctx.pending_reads and ctx.order_id == OID


def native(*entries):
    first, *rest = entries
    for i, row in enumerate(rest):
        child = row.tool_calls[0]
        child.id = f"child-{i}"
        first.tool_calls.append(child)
    return first


async def test_native_tool_calls_share_read_plan():
    ctx,shop,orders = setup()
    msg = native(call("get_fulfillment",order_id=OID), call("check_refund",order_id=OID,extra_yuan=400))
    result = await run(ctx,shop,orders,msg)
    assert result["budget_offer"]["extra"]==400 and result["tools"]==["inspect_order"]


@pytest.mark.parametrize("second", [
    call("review_cancel",order_id=OID), call("service",topic="checkout"),
    call("service",topic="manage"), call("service",topic="refunds",all_refunds=True),
    call("check_refund",order_id=str(uuid4())), call("get_fulfillment",order_id=OID),
    call("service",topic="unknown"), call("get_fulfillment",order_id="invalid"),
])
async def test_no_partial_execution_when_batch_invalid(second):
    ctx,shop,orders=setup()
    msg=native(call("get_fulfillment",order_id=OID), second)
    result=await run(ctx,shop,orders,msg)
    assert result["stop_reason"]=="invalid_call" and not result["tools"]
    assert not shop.read.called and not orders.mock_calls


@pytest.mark.parametrize("guest,target",[(True,OID),(False,None),(False,str(uuid4()))])
async def test_guest_or_unbound_target_cannot_start_batch(guest,target):
    ctx,shop,orders=setup()
    ctx.order_id=target
    shop=Shopping(None,not guest,None,[])
    result=await run(ctx,shop,orders,request("eligibility","delivery"))
    assert not result["tools"] and not orders.mock_calls


@pytest.mark.parametrize("failure",["login_required","not_found"])
async def test_private_failure_discards_siblings(failure):
    ctx,shop,orders=setup()
    orders.get_fulfillment.return_value=dict(error=failure)
    result=await run(ctx,shop,orders,request("eligibility","delivery"))
    assert "refund_options" not in result and not ctx.offer and not ctx.pending_reads
    assert result["stop_reason"] in ("login_required","clarify") and not ctx.order_id


async def test_conflicting_snapshot_never_generates_offer():
    ctx,shop,orders=setup()
    orders.get_fulfillment.return_value.update(status="SHIPPING")
    result=await run(ctx,shop,orders,request("eligibility","delivery"))
    assert result["stop_reason"]=="clarify" and "不一致" in result["answer"]
    assert not ctx.offer and "refund_options" not in result and ctx.pending_reads["parts"]==["eligibility","delivery"]


async def test_checkpoint_survives_restart_and_cannot_cross_owner(tmp_path):
    ctx,shop,orders=setup()
    orders.refund_options.side_effect=httpx.ReadTimeout("synthetic")
    result=await run(ctx,shop,orders,request("delivery","eligibility"))
    assert result["stop_reason"]=="partial" and "【物流】" in result["answer"]
    assert ctx.pending_reads["parts"]==["eligibility"] and "events" not in ctx.pending_reads
    path=tmp_path/"session.sqlite"
    key=ChatSessions(path).commit(None,"buyer-a",0,ctx,{"question":"查物流和售后"})
    with pytest.raises(StaleSession):
        ChatSessions(path).load(key,["buyer-b"])
    _, restored=ChatSessions(path).load(key,["buyer-a"])
    orders.refund_options.side_effect=None
    fixed=await run(restored,Shopping(None,True,None,[]),orders,call("retry_order_checks"),"重查失败项")
    assert fixed["refund_options"]["orderId"]==OID and not restored.pending_reads
    assert orders.get_fulfillment.await_count==1 and orders.refund_options.await_count==2


@pytest.mark.parametrize("switch",["expired","new_order","guest","replayed"])
async def test_checkpoint_rejected_outside_scope(switch):
    ctx,shop,orders=setup()
    ctx.pending_reads=dict(order_id=OID,parts=["eligibility"],expires=int(time())+60)
    if switch=="expired":
        ctx.pending_reads["expires"]=1
    elif switch=="new_order":
        ctx.order_id=str(uuid4())
    elif switch=="guest":
        await run(ctx,Shopping(None,False,None,[]),orders,say("你好"),"你好")
    else:
        await run(ctx,shop,orders,call("retry_order_checks"))
        orders.reset_mock()
    result=await run(ctx,Shopping(None,True,None,[]),orders,call("retry_order_checks"))
    assert not result["tools"] and not orders.mock_calls


async def test_cancellation_collects_all_tasks():
    _,shop,orders=setup()
    started=asyncio.Event()
    active=set()

    async def wait(path):
        active.add(path)
        if len(active)==2:
            started.set()
        try:
            await asyncio.Future()
        finally:
            active.remove(path)

    shop.read.side_effect=wait
    task=asyncio.create_task(execute(InspectOrder(order_id=UUID(OID),parts=["cart","refunds"]),orders,shop))
    await asyncio.wait_for(started.wait(),1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not active


async def test_timeout_is_not_empty_cart():
    _,shop,orders=setup()
    async def latency(_):
        await asyncio.sleep(1)
    shop.read.side_effect=latency
    rows=await execute(InspectOrder(order_id=UUID(OID),parts=["cart","delivery"]),orders,shop,timeout=.01)
    assert rows[0].error=="timeout" and rows[1].data["status"]=="COMPLETED"


async def test_retry_counts_unreported_attempt_against_budget():
    messages=[dict(role="user",content="hello")]
    cap=estimate(messages)+estimate([])+64
    budget=TurnBudget(cap)
    create=AsyncMock(side_effect=APIConnectionError(request=httpx.Request("POST","http://localhost")))
    async def attempt(**req):
        return await budget.invoke(create,**req)
    with pytest.raises(BudgetExceeded):
        await infer(attempt,messages=messages,max_tokens=64)
    assert create.await_count==1 and budget.spent==cap


async def test_budget_stops_before_second_inference():
    ctx,shop,orders=setup()
    usage=SimpleNamespace(prompt_tokens=0, completion_tokens=5)
    budget=TurnBudget(50000)
    async def model(messages,tools):
        if not budget.attempts:
            # 第二轮会收起已用完的工具。按首轮实际输入规模模拟计费，不假设后续请求更长。
            usage.prompt_tokens=estimate(messages)+estimate(tools)
            budget.limit=usage.prompt_tokens+64
        result=await budget.invoke(create,messages=messages,tools=tools,max_tokens=64)
        return result.message
    create=AsyncMock(return_value=SimpleNamespace(message=call("catalog",display_limit=1),usage=usage))
    from tests.runtime.test_feedback import store
    shop.read.return_value=store()
    result=await run_agent_turn("推荐一台笔记本",orders,model,context=ctx,shopping=shop)
    assert result["stop_reason"]=="limit" and result["model_calls"]==1
    assert budget.spent==usage.prompt_tokens+5 and create.await_count==1


async def test_schema_optimization_preserves_named_title():
    assert compact_schema({"title":"T","properties":{"title":{"title":"Title","type":"string"}}})=={
        "properties":{"title":{"type":"string"}}}


@pytest.mark.parametrize("sku", ["mac", None])
async def test_active_refund_and_open_offer_require_new_snapshot(sku):
    ctx, shop, orders = setup()
    shop.read.return_value = [dict(orderId=OID, skuId=sku, status="REVIEW", amountFen=599900)]
    result = await run(ctx, shop, orders, request("eligibility", "refunds"))
    assert result["stop_reason"] == "clarify" and "refund_options" not in result
    assert not ctx.offer and ctx.pending_reads["parts"] == ["eligibility", "refunds"]


@pytest.mark.parametrize("locator", ["find_purchases", "list_my_orders"])
@pytest.mark.parametrize("count", [1, 2])
async def test_order_lookup_carries_requested_parts_only_after_unique_match(locator, count):
    ctx, shop, orders = setup()
    ctx.order_id = None
    rows = orders.purchases.return_value["orders"]
    if count == 2:
        rows.append(dict(rows[0], order_id=str(uuid4())))
    orders.list_my_orders.return_value = dict(orders=rows)
    params = {} if locator == "find_purchases" else dict(day="2026-12-01")
    model = AsyncMock(return_value=call(locator, parts=["delivery","eligibility"], extra_yuan=800, **params))
    result = await run_agent_turn("查之前那台的物流和退货资格，想加800换新", orders,
                                   model, context=ctx, shopping=shop)
    if count == 1:
        assert model.await_count == 1
        assert result["budget_offer"]["extra"] == 800 and "【物流】" in result["answer"]
        orders.get_fulfillment.assert_awaited_once_with(UUID(OID))
        orders.refund_options.assert_awaited_once_with(UUID(OID))
    else:
        orders.get_fulfillment.assert_not_awaited()
        orders.refund_options.assert_not_awaited()
        assert "refund_options" not in result and not ctx.offer


async def test_reselection_requires_only_eligibility_not_an_unrelated_second_read():
    shop = Shopping(None, True, None, [])
    shop.read = AsyncMock()
    orders = mock_orders()
    model = AsyncMock(return_value=call("find_purchases", parts=["eligibility"], extra_yuan=1000))
    result = await run_agent_turn("上次买的能退吗，想加1000元重选", orders, model, shopping=shop)
    assert result["budget_offer"]["baseFen"] == 599900 and result["budget_offer"]["extra"] == 1000
    orders.refund_options.assert_awaited_once_with(UUID(OID))
    orders.get_fulfillment.assert_not_awaited()
    shop.read.assert_not_awaited()


@pytest.mark.parametrize("status,code,reason",[
    (402,"insufficient_balance_error","balance"),(402,"unknown","http"),(429,"rate_limit","http")])
async def test_provider_failure_is_classified_without_logging_raw_message(monkeypatch,status,code,reason):
    from openai import AsyncOpenAI
    from app.api import chat as chat_api
    from unittest.mock import Mock
    ctx,shop,orders=setup()
    event=Mock()
    monkeypatch.setattr(chat_api,"balance",chat_api.BalanceGuard())
    monkeypatch.setattr(chat_api.obs,"balance_blocked",Mock())
    monkeypatch.setattr(chat_api.obs,"event",event)
    monkeypatch.setenv("OPENAI_MODEL_ID","mock")
    monkeypatch.setenv("OPENAI_API_KEY","fake")
    upstream=Mock(return_value=httpx.Response(status,json={"error":{"code":code,"message":"private-provider-detail"}}))
    monkeypatch.setattr(chat_api,"AsyncOpenAI",lambda **kw: AsyncOpenAI(
        **kw, base_url="http://localhost/v1",http_client=httpx.AsyncClient(transport=httpx.MockTransport(upstream))))
    result=await chat_api.ask_model("你好",orders,ctx,shop)
    assert result["stop_reason"]=="model_error" and upstream.call_count==1
    event.assert_any_call("model_http_error",status=status,reason=reason)
    assert "private-provider-detail" not in str(result)+str(event.call_args_list)


@pytest.mark.parametrize("provider,details,expected", [
    (30, 20, 30), (None, 45, 45), (0, None, 0), (None, None, None),
    (110, None, None), (-1, 0, None), (True, None, None)
])
def test_input_cache_accounting(provider, details, expected):
    from app.model.client import reported_usage
    raw = SimpleNamespace(prompt_tokens=100, completion_tokens=7, prompt_cache_hit_tokens=provider,
                          prompt_tokens_details=SimpleNamespace(cached_tokens=details))
    totals = reported_usage(raw)
    assert totals.get("cached_input_tokens") == expected
    assert totals["input_tokens"] == 100 and totals["output_tokens"] == 7
