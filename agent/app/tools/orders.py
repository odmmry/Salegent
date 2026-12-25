"""订单只读工具。每次请求单独绑定顾客凭证，身份由商城验证，模型只能指定日期或订单号。"""
from datetime import date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
from app.infrastructure.observability import headers
from app.infrastructure.service_urls import STORE_URL
from app.tools.refund_options import RefundOptions
from app.tools.payment_review import PaymentReview
from pydantic import BaseModel, ConfigDict, ValidationError

SHOP_ZONE = ZoneInfo("Asia/Shanghai")


class _Item(BaseModel):
    name: str
    quantity: int


class _Event(BaseModel):
    status: str
    time: int


class _Order(BaseModel):
    """只解析查发货需要的字段，避免把支付流水等原始数据带进模型上下文。"""
    orderId: UUID
    createdAt: int
    status: str
    items: list[_Item]
    events: list[_Event]
    trackingDelayed: bool = False

    def tracking_notice(self):
        """按日期或购买记录定位时同样标明延迟，避免后续直接用摘要回答成实时状态。"""
        if not self.trackingDelayed:
            return {}
        return {"tracking_delayed": True, "events": [event.model_dump() for event in self.events]}


class _History(BaseModel):
    model_config = ConfigDict(strict=True)
    code: int
    data: list[_Order]


class OrderTools:
    """仅供服务端构造。两个工具复用 Java 的本人订单接口，每次重新查询以获取最新状态。"""

    def __init__(self, access_token: str | None, *, base_url: str = STORE_URL,
                 transport: httpx.AsyncBaseTransport | None = None):
        self._token = access_token
        self._base_url = base_url
        self._transport = transport

    async def _history(self) -> list[_Order] | str:
        if not self._token:
            return "login_required"
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url, headers=headers(), cookies={"SALEGENT_ACCESS": self._token},
                timeout=5, trust_env=False, transport=self._transport,
            ) as client:
                response = await client.get("/api/user/orders")
            if response.status_code == 401:
                return "login_required"
            response.raise_for_status()
            history = _History.model_validate_json(response.content)
            return history.data if history.code == 1 else "unavailable"
        except httpx.TimeoutException:
            return "timeout"
        except (httpx.HTTPError, ValidationError):
            return "unavailable"

    async def list_my_orders(self, day: date) -> dict:
        """按商城当地自然日查本人订单，保留所有候选，避免替顾客猜测是哪一笔。"""
        rows = await self._history()
        if isinstance(rows, str):
            return {"error": rows}
        start = int(datetime.combine(day, datetime.min.time(), SHOP_ZONE).timestamp())
        return {"orders": [
            {"order_id": str(row.orderId), "status": row.status,
             **row.tracking_notice(), "items": [item.model_dump() for item in row.items]}
            for row in rows if start <= row.createdAt < start + 86400
        ]}

    async def purchases(self) -> dict:
        """仅供用户指代历史购买时选择。多个候选不猜测，不传递地址、流水或交易金额。"""
        rows = await self._history()
        if isinstance(rows, str):
            return {"error": rows}
        paid = [r for r in rows if r.status in {
            "PAID","SHIPPING","SHIPPED","IN_TRANSIT","DELIVERED","COMPLETED","AFTER_SALE","REFUNDED"}]
        paid.sort(key=lambda r:r.createdAt, reverse=True)
        return {"orders": [
            dict(order_id=str(r.orderId), status=r.status, **r.tracking_notice(),
                 day=datetime.fromtimestamp(r.createdAt, SHOP_ZONE).date().isoformat(),
                 name="、".join(i.name for i in r.items)[:100]) for r in paid[:6]]}

    async def get_fulfillment(self, order_id: UUID) -> dict:
        """只返回本人订单的已记录事件。查询失败时不能推断是否发货。"""
        rows = await self._history()
        if isinstance(rows, str):
            return {"error": rows}
        for row in rows:
            if row.orderId == order_id:
                return {"order_id": str(order_id), "status": row.status,
                        **({"tracking_delayed": True} if row.trackingDelayed else {}),
                        "events": [event.model_dump() for event in row.events]}
        return {"error": "not_found"}

    async def refund_options(self, order_id: UUID) -> dict:
        return await self._owned(order_id, f"refunds/{order_id}/options", RefundOptions)

    async def payment_records(self, order_id: UUID, *, verify: bool) -> dict:
        path = f"orders/{order_id}/payment-records?verify={str(verify).lower()}"
        result = await self._owned(order_id, path, PaymentReview)
        if "options" in result and (result["options"].verdict == "LOCAL") == verify:
            return {"error":"unavailable"}
        return result

    async def _owned(self, order_id: UUID, path: str, schema: type[RefundOptions] | type[PaymentReview]) -> dict:
        """仅从固定的本人订单接口读取，404 不区分未找到与归属不匹配。"""
        if not self._token:
            return {"error": "login_required"}
        try:
            async with httpx.AsyncClient(base_url=self._base_url, headers=headers(), trust_env=False,
                                         cookies={"SALEGENT_ACCESS": self._token}, timeout=5,
                                         transport=self._transport) as client:
                response = await client.get(f"/api/user/{path}")
            if response.status_code == 401:
                return {"error": "login_required"}
            if response.status_code == 404:
                return {"error": "not_found"}
            response.raise_for_status()
            body = response.json()
            if isinstance(body, dict) and body.get("code") == 1:
                options = schema.model_validate(body.get("data"))
                if options.orderId == order_id:
                    return {"options": options}
        except (httpx.HTTPError, ValueError):
            pass
        return {"error": "unavailable"}
