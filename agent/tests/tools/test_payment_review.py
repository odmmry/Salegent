"""扣款调查只读，核查依据随订单和查询轮次更新。"""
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
LOCAL = dict(orderId=OID, dueFen=599900, recorded=1, attempts=2, failed=1, verdict="LOCAL",
             refundedFen=0, pendingRefundFen=0)
EXCESS = dict(LOCAL, verdict="EXCESS", charges=2, grossFen=1199800, excessFen=599900)
SINGLE = dict(LOCAL, verdict="SINGLE", charges=1, grossFen=599900, excessFen=0)


def call(name="query_payment_status", **args):
    return ChatCompletionMessage(role="assistant", tool_calls=[
        dict(id=str(uuid4()), type="function", function=dict(name=name, arguments=json.dumps(args or dict(order_id=OID))))])


def store(*rows):
    replies = iter(rows)

    def serve(req):
        row = next(replies)
        assert req.method == "GET" and req.url.path == f"/api/user/orders/{OID}/payment-records"
        assert req.headers["cookie"] == "SALEGENT_ACCESS=buyer"
        return httpx.Response(200, json=dict(code=1, data=row))

    return OrderTools("buyer", transport=httpx.MockTransport(serve))


async def ask(orders, *steps, ctx=None, signed=True, page=True, text="怎么扣了两次款？"):
    ctx = ctx or ChatContext()
    shop = Shopping(None, signed, Page(kind="order", order_id=OID) if page else None, [])
    model = AsyncMock(side_effect=steps)
    result = await run_agent_turn(text, orders, model, context=ctx, shopping=shop)
    ctx.remember(text, result)
    return result, model


async def test_cross_check_no_staff_text_in_history_or_model_and_refresh():
    ctx = ChatContext()
    ticket = dict(ticketId=str(uuid4()), reply="客服回执样本")
    orders = store(dict(LOCAL, ticket=ticket), dict(EXCESS, ticket=ticket, refundedFen=100, pendingRefundFen=200), SINGLE)
    result, model = await ask(orders, call("list_payment_records"), call(), ctx=ctx)
    assert result["tools"] == ["list_payment_records", "query_payment_status"]
    assert result["payment_review"]["ticket"] == ticket
    assert result["action"] == "payment_review" and "11,998.00" in result["answer"]
    assert "不能证明" in result["answer"] and "处理中" in result["answer"]
    for fragment in ("客服回执样本", "11,998.00"):
        assert fragment not in str(ctx.history) and fragment not in str(model.call_args_list)
    assert ctx.order_id == OID
    result, _ = await ask(orders, call(), ctx=ctx, page=False, text="再查一下这单")
    assert "失败尝试" in result["answer"] and not result["payment_review"]["ticket"]


@pytest.mark.parametrize("verdict,reason", [("PENDING","payment_unverified"), ("MISMATCH","payment_unverified"),
                                            ("UNAVAILABLE","payment_unavailable")])
async def test_unknown_is_never_reported_as_no_charge(verdict, reason):
    result, _ = await ask(store(dict(LOCAL, verdict=verdict)), call())
    assert result["stop_reason"] == reason and result["action"] == "payment_review"
    assert result["payment_review"]["charges"] is None and "只查到" not in result["answer"]


@pytest.mark.parametrize("invalid", [LOCAL, dict(SINGLE, charges=2), dict(SINGLE, grossFen=1),
                                     dict(EXCESS, excessFen=0), dict(EXCESS, attempts=1),
                                     dict(SINGLE, orderId=str(uuid4())), dict(SINGLE, verdict="UNAVAILABLE")])
async def test_untrusted_statement_rejected(invalid):
    assert await store(invalid).payment_records(UUID(OID), verify=True) == {"error": "unavailable"}


@pytest.mark.parametrize("signed,page,oid", [(False,True,OID), (True,False,OID), (True,True,str(uuid4()))])
async def test_guest_or_invented_target_cannot_fetch(signed, page, oid):
    orders = AsyncMock(spec=OrderTools)
    result, _ = await ask(orders, call(order_id=oid), signed=signed, page=page)
    assert result["stop_reason"] == "invalid_call" and not orders.mock_calls


async def test_lookup_by_date_then_check_singleton():
    orders = store(SINGLE)
    orders.list_my_orders = AsyncMock(return_value={"orders":[dict(order_id=OID, status="PAID")]})
    result, _ = await ask(orders, call("list_my_orders", day="2026-12-10"), call(),
                          page=False, text="12 月 10 日的订单是不是重复收款了？")
    assert result["payment_review"]["verdict"] == "SINGLE"


async def test_local_only_does_not_imply_bank_confirmation():
    result, _ = await ask(store(LOCAL), call("list_payment_records"), ChatCompletionMessage(role="assistant", content="DONE"))
    assert result["payment_review"]["verdict"] == "LOCAL"
    assert result["stop_reason"] == "payment_unverified" and "尚未核对" in result["answer"]
