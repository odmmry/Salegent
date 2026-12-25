"""用脚本化模型重放决策，验证事实来源、参数边界和停止条件。"""
import asyncio
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from openai.types.chat import ChatCompletionMessage

from app.main import app
from app.runtime.orchestration import run_agent_turn
from app.tools.orders import OrderTools

pytestmark = pytest.mark.anyio
OID = str(uuid4())
ROW = dict(order_id=OID, status="PAID", items=[{"name": "private"}])


@pytest.fixture
def anyio_backend():
    return "asyncio"


def action(name="list_my_orders", **args):
    return ChatCompletionMessage(role="assistant", tool_calls=[
        dict(id="call", type="function", function=dict(
            name=name, arguments=json.dumps(args or {"day": "2026-01-01"})))
    ])


@pytest.fixture
def orders():
    mock = AsyncMock(spec=OrderTools)
    mock.list_my_orders.return_value = {"orders": [ROW]}
    mock.get_fulfillment.return_value = dict(order_id=OID, status="SHIPPING", events=[])
    return mock


async def test_two_rounds(orders):
    model = AsyncMock(side_effect=[action(), action("get_fulfillment", order_id=OID)])
    result = await run_agent_turn("查元旦物流", orders, model)
    assert result["tools"] == ["list_my_orders", "get_fulfillment"]
    assert "仓库打包中" in result["answer"]
    observation = model.call_args.args[0][-1]
    assert observation["tool_call_id"] == "call"
    assert json.loads(observation["content"]) == {"status":"SUCCESS", "issue":None, "data":{"order_id": OID, "status": "PAID"}}


async def test_fabricated_text_is_never_a_fact(orders):
    done = ChatCompletionMessage(role="assistant", content="已经签收")
    result = await run_agent_turn("查订单", orders, AsyncMock(return_value=done))
    assert result["stop_reason"] == "clarify"
    result = await run_agent_turn("查元旦订单", orders, AsyncMock(side_effect=[action(), done]))
    assert "等待发货" in result["answer"] and "签收" not in result["answer"]


@pytest.mark.parametrize("rows,reason", [([], "empty"), ([ROW, ROW], "clarify")])
async def test_no_guess(orders, rows, reason):
    orders.list_my_orders.return_value = {"orders": rows}
    result = await run_agent_turn("查元旦订单", orders, AsyncMock(return_value=action()))
    assert result["stop_reason"] == reason
    orders.get_fulfillment.assert_not_called()


@pytest.mark.parametrize("call", [
    action("refund"), action(day="2026-01-01", customer_id=7),
    action(day="invalid"), action("get_fulfillment", order_id=OID),
])
async def test_no_unauthorized_actions(orders, call):
    result = await run_agent_turn("查元旦订单", orders, AsyncMock(return_value=call))
    assert result["stop_reason"] == "invalid_call" and not result["tools"]


async def test_stop_repeated_calls(orders):
    result = await run_agent_turn("查元旦订单", orders, AsyncMock(return_value=action()))
    assert result["stop_reason"] == "repeat"
    assert orders.list_my_orders.await_count == 1


async def test_bound_rounds(orders):
    model = AsyncMock(side_effect=[action(day=f"2026-01-0{i}") for i in range(1, 6)])
    result = await run_agent_turn("查最近订单", orders, model)
    assert result["stop_reason"] == "limit" and result["model_calls"] == 4


async def test_deadline(orders):
    async def slow(*args):
        await asyncio.sleep(1)
    result = await run_agent_turn("查发货", orders, slow, seconds=0.01)
    assert result["stop_reason"] == "timeout"
    assert "未发货" not in result["answer"]


async def test_api_requires_login():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/user/agent/orders", json={"question": "发货了吗"})
        assert response.status_code == 401


async def test_followup_refreshes_status_and_discards_old_target(orders):
    from app.session.context import OrderContext
    context = OrderContext()
    done = ChatCompletionMessage(role="assistant", content="DONE")
    await run_agent_turn("发货了吗", orders, AsyncMock(return_value=done), context=context)
    assert context.pending
    model = AsyncMock(side_effect=[action(), done])
    await run_agent_turn("元旦买的", orders, model, context=context)
    assert "补充条件" in model.call_args.args[0][0]["content"]
    assert context.order_id == OID
    model = AsyncMock(return_value=action("get_fulfillment", order_id=OID))
    result = await run_agent_turn("那现在呢", orders, model, context=context)
    assert "打包" in result["answer"]
    result = await run_agent_turn(f"改查 {uuid4()}", orders, model, context=context)
    assert result["stop_reason"] == "invalid_call"
    assert context.order_id is None and orders.get_fulfillment.await_count == 1


async def test_session_isolation_expiry_and_capacity():
    from app.session.context import ContextStore, OrderContext
    store = ContextStore(capacity=1)
    key = store.save("customer-a", OrderContext(OID))
    assert store.load("customer-b", key) is None
    store.load("customer-a", key).order_id = None
    assert store.load("customer-a", key).order_id == OID
    store.save("customer-b", OrderContext())
    assert store.load("customer-a", key) is None
    expired = ContextStore(ttl=0)
    assert expired.load("a", expired.save("a", OrderContext())) is None


async def test_refresh_is_not_a_new_order_date(orders):
    from app.session.context import OrderContext
    context = OrderContext(OID)
    model = AsyncMock(return_value=action())
    result = await run_agent_turn("那现在呢？", orders, model, context=context)
    assert result["stop_reason"] == "invalid_call"
    orders.list_my_orders.assert_not_called()
    assert [s["function"]["name"] for s in model.call_args.args[1]] == ["get_fulfillment"]
    context = OrderContext(OID)
    model = AsyncMock(side_effect=[action(), ChatCompletionMessage(role="assistant", content="DONE")])
    await run_agent_turn("改查今天买的", orders, model, context=context)
    orders.list_my_orders.assert_awaited_once()


@pytest.mark.parametrize("lookup,status", [
    ({"error": "timeout"}, "UNAVAILABLE"),
    ({"orders": []}, "NO_MATCH"),
    ({"orders": [ROW, dict(ROW, order_id=str(uuid4()))]}, "MISSING_INFORMATION"),
])
async def test_new_date_invalidates_previous_lookup(orders, lookup, status):
    from app.session.context import ChatContext
    from app.tools.catalog import Shopping
    context = ChatContext(order_id=OID)
    orders.list_my_orders.return_value = lookup
    model = AsyncMock(side_effect=[action(), action("get_fulfillment", order_id=OID)])
    result = await run_agent_turn("换成一月一日那笔", orders, model, context=context,
                                   shopping=Shopping(None, True, None, []))
    first, second = model.call_args_list
    assert "get_fulfillment" in {t["function"]["name"] for t in first.args[1]}
    assert "get_fulfillment" not in {t["function"]["name"] for t in second.args[1]}
    assert json.loads(second.args[0][-1]["content"])["status"] == status
    assert result["stop_reason"] == "invalid_call" and context.order_id is None
    orders.get_fulfillment.assert_not_awaited()
