"""模拟 Java 的 HTTP 边界，验证工具只读、身份传递、日期筛选及错误语义。"""
from datetime import date
from uuid import UUID, uuid4

import httpx
import pytest

from app.tools.orders import OrderTools

pytestmark = pytest.mark.anyio
DAY = date(2026, 1, 1)
START = 1767196800  # 北京时间 2026-01-01 零点


@pytest.fixture
def anyio_backend():
    return "asyncio"


def order(offset=0):
    return dict(orderId=str(uuid4()), createdAt=START + offset, status="PAID",
                items=[dict(name="电脑", quantity=1, unitFen=100)], events=[],
                transactionId="private", proposalId="internal")


def tools(handler):
    def serve(request):
        assert request.method == "GET"
        assert request.url.raw_path == b"/api/user/orders"
        assert request.headers["cookie"] == "SALEGENT_ACCESS=buyer"
        return handler()
    return OrderTools("buyer", transport=httpx.MockTransport(serve))


async def test_calendar_and_minimal_fields():
    rows = [order(i) for i in (-1, 0, 86399, 86400)]
    client = tools(lambda: httpx.Response(200, json={"code": 1, "data": rows}))
    assert await client.list_my_orders(DAY) == {"orders": [
        dict(order_id=row["orderId"], status="PAID", items=[dict(name="电脑", quantity=1)])
        for row in rows[1:3]
    ]}
    assert await client.get_fulfillment(uuid4()) == {"error": "not_found"}


async def test_fresh_details():
    row = order()
    client = tools(lambda: httpx.Response(200, json={"code": 1, "data": [row]}))
    assert (await client.list_my_orders(DAY))["orders"][0]["status"] == "PAID"
    row.update(status="SHIPPED", events=[dict(status="SHIPPED", time=START + 300)])
    assert await client.get_fulfillment(UUID(row["orderId"])) == dict(
        order_id=row["orderId"], status="SHIPPED", events=row["events"])


@pytest.mark.parametrize("status,body,expected", [
    (200, {"code": 1, "data": []}, {"orders": []}),
    (401, {}, {"error": "login_required"}),
    (500, {}, {"error": "unavailable"}),
    (200, {"code": 0, "data": []}, {"error": "unavailable"}),
    (200, {"code": 1, "data": [{}]}, {"error": "unavailable"}),
])
async def test_result_states(status, body, expected):
    assert await tools(lambda: httpx.Response(status, json=body)).list_my_orders(DAY) == expected


async def test_timeout_and_missing_identity():
    def timeout():
        raise httpx.ReadTimeout("slow")
    assert await tools(timeout).get_fulfillment(uuid4()) == {"error": "timeout"}
    assert await OrderTools(None).list_my_orders(DAY) == {"error": "login_required"}


async def test_delayed_tracking_is_last_known_even_when_resolved_by_date():
    from app.runtime.orchestration import describe
    row = dict(order(), status="IN_TRANSIT", trackingDelayed=True,
               events=[dict(status="IN_TRANSIT", time=START + 300)])
    client = tools(lambda: httpx.Response(200, json={"code": 1, "data": [row]}))
    for item in [(await client.list_my_orders(DAY))["orders"][0],
                 (await client.purchases())["orders"][0],
                 await client.get_fulfillment(UUID(row["orderId"]))]:
        answer = describe(item)
        assert "同步延迟" in answer and "上次记录为运输中" in answer and "00:05" in answer
        assert "当前为" not in answer
