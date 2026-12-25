"""单轮独立查询。只有经过校验的固定读操作可以入组，子任务不改会话或创建交易。"""
import asyncio
import json
from dataclasses import dataclass
from datetime import date
from time import perf_counter, time
from typing import Literal
from uuid import UUID

import httpx
from pydantic import BaseModel, Field, ValidationError, model_validator

from app.infrastructure import observability as obs
from app.runtime.loop import Arguments, Stop

Part = Literal["delivery", "eligibility", "refunds", "cart"]
LABELS = {"delivery": "物流", "eligibility": "退货资格", "refunds": "退款进度", "cart": "购物车"}


class Lookup(Arguments):
    """查单时可同时声明后续读需求。未定位到唯一订单时不会执行这些查询。"""
    parts: list[Part] | None = Field(None, min_length=1, max_length=4,
        description="列齐明确要求的项目，查到唯一订单后自动执行。物流 delivery、能否退 eligibility、已有退款进度 refunds、购物车 cart。退后加钱重选只填 eligibility，不能凑项。")
    extra_yuan: int | None = Field(None, ge=0, le=1000000, description="仅退后重选时明确追加的整数元")

    @model_validator(mode="after")
    def distinct(self):
        if self.parts and len(set(self.parts)) != len(self.parts):
            raise ValueError("重复查询")
        if self.extra_yuan is not None and "eligibility" not in (self.parts or []):
            raise ValueError("未核对退货资格")
        return self


class LookupDay(Lookup):
    day: date


class ReadSet(Lookup):
    order_id: UUID
    parts: list[Part] = Field(min_length=1, max_length=4)


class InspectOrder(ReadSet):
    parts: list[Part] = Field(min_length=2, max_length=4, description="只选本次要查的两到四项")


class PendingReads(ReadSet):
    """只记失败项和作用域。不会持久化回包或重放上一轮的确认操作。"""
    expires: int

    def valid_for(self, target):
        return str(self.order_id) == target and self.expires > time()

    @classmethod
    def restore(cls, raw, target):
        if raw:
            try:
                plan = cls.model_validate_json(json.dumps(raw))
                if plan.valid_for(target):
                    return plan
            except ValidationError:
                pass
        return None


def combine(calls, available, target):
    """兼容模型原生多工具返回。整组先验权，任意一项不合法时不执行子集。"""
    if not target or "inspect_order" not in available or not 2 <= len(calls) <= 4:
        return None
    if not all(c.type == "function" and c.id for c in calls) or len({c.id for c in calls}) != len(calls):
        return None
    parts, extra = [], None
    for call in calls:
        name = call.function.name
        if name not in {"get_fulfillment", "check_refund", "service"} or name not in available:
            return None
        tool = available[name]
        try:
            args = tool.args.model_validate_json(call.function.arguments)
        except ValidationError:
            return None
        if tool.allowed and not tool.allowed(args):
            return None
        if name == "service":
            if args.topic not in ("cart", "refunds") or args.all_refunds:
                return None
            parts.append(args.topic)
        else:
            if str(args.order_id) != target:
                return None
            parts.append("eligibility" if name == "check_refund" else "delivery")
            if name == "check_refund":
                extra = args.extra_yuan
    if len(set(parts)) != len(parts):
        return None
    return "inspect_order", InspectOrder(order_id=UUID(target), parts=parts, extra_yuan=extra).model_dump_json()


class _CartItem(BaseModel, strict=True):
    name: str
    quantity: int = Field(gt=0)
    issue: str | None


class _Cart(BaseModel, strict=True):
    items: list[_CartItem]
    totalFen: int = Field(ge=0)


class _Refund(BaseModel, strict=True):
    exchange: bool = False
    orderId: str
    skuId: str | None
    amountFen: int = Field(ge=0)
    status: str


@dataclass(frozen=True)
class Read:
    part: Part
    data: object = None
    error: str | None = None


async def _read(part, plan, orders, shopping):
    if part in ("eligibility", "delivery"):
        fetch = orders.refund_options if part == "eligibility" else orders.get_fulfillment
        row = await fetch(plan.order_id)
        if "error" in row:
            return Read(part, error=row["error"])
        oid = row["options"].orderId if part == "eligibility" else row["order_id"]
        if str(oid) != str(plan.order_id):
            return Read(part, error="not_found")
        return Read(part, row["options"] if part == "eligibility" else row)
    data = await shopping.read(part)
    if isinstance(data, Stop):
        return Read(part, error=data.reason)
    if part == "cart":
        return Read(part, _Cart.model_validate(data).model_dump())
    if not isinstance(data, list):
        return Read(part, error="unavailable")
    rows = [_Refund.model_validate(r) for r in data]
    return Read(part, [r.model_dump() for r in rows if r.orderId == str(plan.order_id)])


async def execute(plan: ReadSet, orders, shopping, *, parallel=True, timeout=5.0):
    """限制组宽和分支耗时。预期读故障彼此隔离，外层取消会收回所有在途任务。"""
    async def branch(part):
        start = perf_counter()
        try:
            async with asyncio.timeout(timeout):
                row = await _read(part, plan, orders, shopping)
        except (TimeoutError, httpx.TimeoutException):
            row = Read(part, error="timeout")
        except (httpx.HTTPError, ValidationError):
            row = Read(part, error="unavailable")
        obs.observe(obs.reads, start, "failed" if row.error else "success", part=part)
        return row

    start = perf_counter()
    if parallel:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(branch(p)) for p in plan.parts]
        rows = [task.result() for task in tasks]
    else:
        rows = [await branch(p) for p in plan.parts]
    obs.event("read_batch", count=len(rows), failed=sum(bool(r.error) for r in rows),
              elapsed_ms=round(1000*(perf_counter()-start), 2), parallel=parallel and len(rows)>1)
    return rows


def checkpoint(plan, failed):
    # 同一次未完成的任务不能靠连续重试无限延长有效期。
    expires = plan.expires if isinstance(plan, PendingReads) else int(time())+600
    return PendingReads(order_id=plan.order_id, parts=failed, expires=expires,
                        extra_yuan=plan.extra_yuan if "eligibility" in failed else None).model_dump(mode="json")


def merge(plan, rows, context, shipping_text, eligibility, service_text):
    """按用户请求顺序合并。登录失效或目标错配时不展示任何并发结果。"""
    errors = {r.error for r in rows}
    if "login_required" in errors:
        return Stop("login_required")
    if "not_found" in errors:
        return Stop("clarify", "未能核对这笔订单，请从我的订单中重新选择。")
    context.order_id = str(plan.order_id)
    data = {r.part: r.data for r in rows if not r.error}
    failed = [r.part for r in rows if r.error]
    options = data.get("eligibility")
    active = {r["skuId"] for r in data.get("refunds", [])
              if r["status"] in {"REVIEW", "WAIT_RETURN", "RETURNING", "REFUNDING", "WAIT_RESHIP", "RESHIPPED"}}
    conflicting_return = options and active and (
        options.mode == "WHOLE" or (options.mode == "RETURN" and (
            None in active or any(i.returnable and i.skuId in active for i in options.items))))
    if options and (conflicting_return or ("delivery" in data and data["delivery"]["status"] != options.status)):
        # 两个 HTTP 请求没有共同的数据库快照，不能拿不同状态下的资格发放确认卡。
        context.pending_reads = checkpoint(plan, plan.parts)
        obs.event("read_conflict", count=len(rows))
        return Stop("clarify", "查询期间各项返回的订单或售后状态不一致，暂不展示申请入口。可以说“重新核对”。")
    lines = []
    reason = "answered"
    for row in rows:
        if row.error:
            text = "本次未能核实。"
        elif row.part == "delivery":
            text = shipping_text(row.data)
        elif row.part == "eligibility":
            result = eligibility(row.data, plan.extra_yuan)
            reason, text = result.reason, result.answer
        elif not (row.data["items"] if row.part == "cart" else row.data):
            text = "购物车为空。" if row.part == "cart" else "本单暂无退款记录。"
        else:
            text = service_text(row.part, row.data)
        lines.append(f"【{LABELS[row.part]}】{text}")
    if failed:
        context.pending_reads = checkpoint(plan, failed)
        obs.event("read_checkpoint", count=len(failed))
        lines.append("可以说“重查失败项”，只补查刚才未核实的部分。")
        if reason == "answered":
            reason = "partial" if data else "unavailable"
    return Stop(reason, "\n".join(lines))
