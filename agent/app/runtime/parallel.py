"""并行只读查询和跨轮补查。只有通过校验的读操作可以入组，子任务不改会话或创建交易。"""
import asyncio
import json
from dataclasses import dataclass
from datetime import date
from time import perf_counter, time
from typing import Literal
from uuid import UUID

import httpx
from pydantic import BaseModel, Field, ValidationError, ValidationInfo, field_validator, model_validator

from app.infrastructure import observability as obs
from app.runtime.loop import Arguments, Feedback, Stop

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


class NewLookup(Lookup):
    """已有待查项时，扩大到新订单必须有本轮来源。引用不能代替身份和订单归属校验。"""
    request_quote: str = Field(min_length=1, max_length=500,
        description="从本轮用户原话逐字摘录要求重新找订单的片段，不得引用历史。补查已有订单用 retry_order_checks。")

    @field_validator("request_quote")
    @classmethod
    def current_request(cls, value, info: ValidationInfo):
        if not value.strip() or value not in (info.context or {}).get("user_message", ""):
            raise ValueError("缺少本轮查单请求的依据")
        return value


class NewLookupDay(NewLookup):
    day: date


class ReadSet(Lookup):
    order_id: UUID
    parts: list[Part] = Field(min_length=1, max_length=4)


class InspectOrder(ReadSet):
    parts: list[Part] = Field(min_length=2, max_length=4, description="只选本次要查的两到四项")


class Retry(Arguments):
    parts: list[Part] | None = Field(None, min_length=1, max_length=4,
        description="仅限本次要求补查的待查项。只有一项待查时可以省略。")


class SelectRetry(Retry):
    parts: list[Part] = Field(min_length=1, max_length=4, description="明确列出要补查的待查项，未选择的项目保留到下次。")


class PendingReads(ReadSet):
    """只记失败项和作用域。不会持久化回包或重放上一轮的确认操作。"""
    expires: int
    coherent: bool = False  # 快照冲突不能拆成多次成功，再拼成一致的状态。

    def valid_for(self, target):
        return str(self.order_id) == target and self.expires > time()

    @classmethod
    def restore(cls, raw, target):
        if raw:
            try:
                plan = cls.model_validate_json(json.dumps(raw))
                if plan.valid_for(target):
                    return plan
            except (ValidationError, TypeError, ValueError):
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


def checkpoint(plan, failed, *, coherent=False):
    # 同一次未完成的任务不能靠连续重试无限延长有效期。
    expires = plan.expires if isinstance(plan, PendingReads) else int(time())+600
    return PendingReads(order_id=plan.order_id, parts=failed, expires=expires, coherent=coherent,
                        extra_yuan=plan.extra_yuan if "eligibility" in failed else None).model_dump(mode="json")


def resume_result(outcome, count, remaining):
    obs.resumptions.labels(outcome).inc()
    obs.event("read_resume_result", outcome=outcome, count=count, remaining=remaining)


async def resume(pending, args, inspect, context):
    """只执行用户选中的待查分支。未选的分支和再次失败的分支共享原始截止时间。"""
    requested = args.parts or pending.parts
    chosen = [p for p in pending.parts if p in requested]
    if len(chosen) != len(requested) or (pending.coherent and chosen != pending.parts):
        resume_result("blocked", 0, len(pending.parts))
        return Feedback("clarify", "invalid_retry_scope", dict(
            available=pending.parts, all_required=pending.coherent,
            guidance="只能补查尚未核实的项目，不得添加其他项目。发生冲突须用户同意一起核对，否则说明原因。"))
    skipped = [p for p in pending.parts if p not in chosen]
    obs.event("read_resumed", count=len(chosen), pending=len(pending.parts))
    plan = pending.model_copy(update={"parts":chosen, "extra_yuan":pending.extra_yuan if "eligibility" in chosen else None})
    result = await inspect(plan)
    if context.order_id != str(pending.order_id):
        resume_result("blocked", len(chosen), 0)
        return result
    updated = context.pending_reads
    remaining = [p for p in pending.parts if p in skipped or p in updated.get("parts", ())]
    if skipped:
        context.pending_reads = checkpoint(pending, remaining, coherent=updated.get("coherent", False))
        note = "仍待核实：" + "、".join(LABELS[p] for p in skipped) + "。"
        result = Stop(result.reason, (result.answer or "") + "\n" + note)
    outcome = "conflict" if updated.get("coherent") else ("remaining" if remaining else "completed")
    resume_result(outcome, len(chosen), len(remaining))
    return result


def merge(plan, rows, context, shipping_text, eligibility, service_text):
    """按用户请求顺序合并。登录失效或目标错配时不展示任何并发结果。"""
    context.pending_reads = {}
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
    incomplete_recheck = isinstance(plan, PendingReads) and plan.coherent and failed
    if incomplete_recheck or (options and (conflicting_return or (
            "delivery" in data and data["delivery"]["status"] != options.status))):
        # 两个 HTTP 请求没有共同的数据库快照，不能拿不同状态下的资格发放确认卡。
        context.pending_reads = checkpoint(plan, plan.parts, coherent=True)
        obs.event("read_conflict", count=len(rows))
        if incomplete_recheck:
            return Stop("clarify", "这次未能完整核对冲突的各项状态，暂不展示申请入口。可以稍后重新核对。")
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
