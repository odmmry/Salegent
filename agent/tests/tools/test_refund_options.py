"""只读售后工具跨层契约。只发 GET，识别身份、原单计价、允许提交的状态和每次重查。"""
import json
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from openai.types.chat import ChatCompletionMessage
from app.session.context import ChatContext
from app.runtime.orchestration import run_agent_turn
from app.shopping.schemas import Page
from app.tools.catalog import Shopping
from app.tools.orders import OrderTools

pytestmark = pytest.mark.anyio
OID = str(uuid4())
LINE = dict(skuId="a", name="电脑", specs="16 GB", unitFen=599900, quantity=2, returnable=0, processing=False)


def options(status="PAID", mode="WHOLE", **kw):
    data = dict(orderId=OID, status=status, mode=mode, wholeFen=1199800 if mode=="WHOLE" else 0,
                items=[LINE] if mode=="WHOLE" else [])
    return {**data, **kw}


def action(name="check_refund", **args):
    return ChatCompletionMessage(role="assistant", tool_calls=[
        dict(id="lookup", type="function", function=dict(name=name, arguments=json.dumps(args or dict(order_id=OID))))])


def store(data, code=200):
    def serve(req):
        assert req.method == "GET" and req.url.path == f"/api/user/refunds/{OID}/options"
        assert req.headers["cookie"] == "SALEGENT_ACCESS=buyer"
        return httpx.Response(code, json=dict(code=1, data=data))
    return OrderTools("buyer", transport=httpx.MockTransport(serve))


async def turn(orders, *actions, ctx=None, signed=True, page=True, text="这笔能退吗？"):
    context = ctx or ChatContext()
    shop = Shopping(None, signed, Page(kind="order", order_id=OID) if page else None, [])
    model = AsyncMock(side_effect=actions)
    result = await run_agent_turn(text, orders, model, context=context, shopping=shop)
    context.remember(text, result)
    return result, model


async def test_confirmation_card_does_not_write_and_followup_is_fresh():
    ctx = ChatContext()
    r, _ = await turn(store(options(secret="private")), action(), ctx=ctx)
    assert r["action"] == "refund" and r["stop_reason"] == "refund_preview"
    assert "11,998.00" in r["answer"] and "secret" not in r["refund_options"]
    assert ctx.order_id == OID and "11,998.00" not in str(ctx.history)
    r, _ = await turn(store(options("SHIPPING","NONE")), action(), ctx=ctx, page=False)
    assert "不支持拦截" in r["answer"] and not r["action"] and "refund_options" not in r


async def test_return_partial_and_blocked_sku():
    rows = [dict(LINE, returnable=1), dict(LINE, skuId="b", processing=True)]
    r, _ = await turn(store(options("DELIVERED", "RETURN", items=rows)), action())
    assert r["refund_options"]["items"] == rows
    assert "验收" in r["answer"] and r["action"] == "refund"


@pytest.mark.parametrize("status", ["AFTER_SALE", "PAYMENT_VERIFYING", "PENDING_PAYMENT", "REFUNDED", "CLOSED"])
async def test_ineligible_never_offers_form(status):
    r, _ = await turn(store(options(status, "NONE")), action())
    assert r["action"] is None and "refund_options" not in r


@pytest.mark.parametrize("signed,page", [(False,True),(False,False),(True,False)])
async def test_cannot_invent_order_or_access_as_guest(signed, page):
    orders = AsyncMock(spec=OrderTools)
    r, model = await turn(orders, action(), signed=signed, page=page)
    assert r["stop_reason"] == "invalid_call" and not orders.mock_calls
    assert "check_refund" not in {t["function"]["name"] for t in model.call_args.args[1]}


@pytest.mark.parametrize("data,code,issue", [
    (None,404,"order_not_found"), (None,503,"orders_unavailable"),
    (dict(options(), orderId=str(uuid4())),200,"orders_unavailable"),
    (dict(options(), wholeFen=1),200,"orders_unavailable"),
    (options("COMPLETED","RETURN",items=[dict(LINE,returnable=3)]),200,"orders_unavailable"),
])
async def test_missing_or_inconsistent_data_never_reaches_card(data,code,issue):
    r, model = await turn(store(data,code), action(), ChatCompletionMessage(role="assistant",content="暂时无法核实。"))
    assert json.loads(model.call_args.args[0][-1]["content"])["issue"] == issue
    assert "refund_options" not in r and "¥" not in r["answer"]


async def test_date_lookup_opens_tool_only_after_single_order():
    orders = AsyncMock(spec=OrderTools)
    orders.list_my_orders.return_value = dict(orders=[dict(order_id=OID, status="PAID")])
    orders.refund_options.return_value = await store(options()).refund_options(UUID(OID))
    r, model = await turn(orders, action("list_my_orders",day="2026-01-01"), action(), page=False)
    menus = [{t["function"]["name"] for t in c.args[1]} for c in model.call_args_list]
    assert "check_refund" not in menus[0] and "check_refund" in menus[1]
    assert r["action"] == "refund"


@pytest.mark.parametrize("all_refunds", [False, True])
async def test_progress_after_preview_is_scoped_unless_all_requested(all_refunds):
    shop = Shopping(None, True, None, [])
    shop.read = AsyncMock(return_value=[
        dict(orderId=OID, status="REVIEW", amountFen=500),
        dict(orderId=str(uuid4()), status="REFUNDED", amountFen=1000)])
    model = AsyncMock(return_value=action("service",topic="refunds",all_refunds=all_refunds))
    r = await run_agent_turn("查一下退款进度", OrderTools(None), model,
                              context=ChatContext(order_id=OID), shopping=shop)
    assert "待审核" in r["answer"]
    assert ("已退款" in r["answer"]) == all_refunds


@pytest.mark.parametrize("sku,expected", [(None,"整单已有售后"), ("x","同一配置的售后")])
async def test_active_case_explains_duplicate_boundary(sku,expected):
    shop = Shopping(None, True, None, [])
    shop.read = AsyncMock(return_value=[dict(orderId=OID, skuId=sku, status="REVIEW", amountFen=500)])
    model = AsyncMock(return_value=action("service", topic="refunds"))
    result = await run_agent_turn("这笔还能再申请吗", OrderTools(None), model,
                                   context=ChatContext(order_id=OID), shopping=shop)
    assert expected in result["answer"] and "不能重复申请" in result["answer"]
    assert not result.get("refund_options")


async def test_exchange_does_not_turn_into_whole_order_refund():
    result,_ = await turn(store(options()),action(),text="这笔订单能换货吗")
    assert not result.get("refund_options") and "没有可换货" in result["answer"]
    eligible = options("COMPLETED","RETURN",items=[dict(LINE,returnable=2,exchangeable=1)])
    result,_ = await turn(store(eligible),action(),text="想换同款")
    assert result["refund_options"]["items"][0]["exchangeable"]==1
    assert result["action"]=="refund" and "同款换货" in result["answer"]
