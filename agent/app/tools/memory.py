"""按需读取顾客确认的长期方案。模型可以请求展示或复用条件，不能写入或删除。"""
import asyncio
from dataclasses import replace
from typing import Literal

from pydantic import Field

from app.infrastructure import observability as obs
from app.memory import saved_plan
from app.runtime.loop import Arguments, Feedback, Stop, Tool
from app.shopping.schemas import Search


class PlanSearch(Search):
    saved_plan_reference: str | None = Field(None, min_length=2, max_length=160,
        description="仅当本轮要求重新加载长期存档，摘录本轮相关原话，如「按我保存的方案」。沿用当前对话、改预算、换款均省略。")


class MemoryRequest(Arguments):
    action: Literal["view", "save", "forget"] = Field(
        description="查看已保存方案、请求确认保存当前条件、请求确认删除已保存方案。不会直接写入。")


class PlanMemory:
    """生命周期为单条消息。只在命中工具时加载，提交时再核对版本，跨轮不缓存。"""

    def __init__(self, sessions, get_owner, shopping):
        self.sessions = sessions
        self.get_owner = get_owner
        self.shop = shopping
        self.guard = None
        self.plan = None
        self.card = None

    def attach(self):
        if not self.shop.signed_in or self.shop.confirmed_search:
            return
        self.shop.tools["catalog"] = replace(self.shop.tools["catalog"], args=PlanSearch, execute=self.search)
        self.shop.tools["selection_memory"] = Tool(
            MemoryRequest, "查看、保存、忘记长期选购方案。先用 update_needs 更新待保存的条件，保存和删除需顾客确认。用已有方案推荐走 catalog(saved_plan_reference=本轮原话)。",
            self.manage, available=lambda: not self.shop.candidates and not self.card)

    async def load(self):
        if self.guard is None:
            owner = await self.get_owner()
            self.plan = await asyncio.to_thread(saved_plan.update, self.sessions, owner)
            self.guard = (owner, self.plan["version"] if self.plan else None)
        return self.plan

    def record(self, action, outcome, **details):
        obs.event("plan_memory", operation=action, outcome=outcome, **details)

    async def manage(self, args):
        current = saved_plan.extract(self.shop.context)
        if args.action == "save" and not current:
            return Stop("clarify", "当前还没有可保存的筛选条件。可以先告诉我预算、品类或配置要求。")
        plan = await self.load()
        if not plan and args.action != "save":
            self.record(args.action, "missing")
            return Stop("empty", "当前账号没有有效的已保存方案。")
        self.card = dict(operation=args.action, version=plan["version"] if plan else None,
                         conditions=plan["conditions"] if plan else {})
        self.record(args.action, "preview")
        if args.action == "save":
            return Stop("preview", "请核对下方列出的条件。确认后仅保存这些条件，有效期 30 天。")
        if args.action == "forget":
            return Stop("preview", "确认删除这份方案吗？删除后将开启新对话，已有聊天记录仍按原期限保留。")
        return Stop("answered", "这是你保存的选购方案。本次对话的临时变化不影响它。")

    async def search(self, args: PlanSearch):
        if args.saved_plan_reference is None:
            return await self.shop.catalog(args)
        # 接受本轮原话中的片段，不允许从聊天摘要、历史按钮操作或系统消息借用指令。
        quote = args.saved_plan_reference.strip()
        if len(quote) < 2 or quote not in self.shop.question:
            self.record("apply", "unbound")
            return Feedback("clarify", "needs_permission", dict(
                applied=self.shop.needs(),
                guidance="未在本轮找到该原话，未读取存档。以最新需求为准。更改当前条件请省略 saved_plan_reference 再查 catalog。"))
        if args.inspect_only or self.shop.failed_constraints or self.shop.locked_needs or self.card:
            return Stop("clarify", "请在新对话中单独使用已保存的方案，以免覆盖正在核对的条件。")
        plan = await self.load()
        if not plan:
            self.record("apply", "missing")
            if self.shop.needs():
                return Feedback("clarify", "needs_permission", dict(
                    applied=self.shop.needs(),
                    guidance="长期存档不存在。当前任务仍在，若用户是改当前条件，请省略 saved_plan_reference 再查 catalog。若明确要求读取存档，说明没有存档。"))
            return Stop("empty", "当前账号没有有效的已保存方案。可以告诉我这次的预算和用途吗？")

        # 明确指定已保存方案时从其快照开始，本轮增删由既有需求校验逻辑处理。
        # 旧商品序号、预览和换款记录不跨选购任务复用。保留独立的订单上下文。
        base = plan["conditions"]
        if args.category and base.get("category") not in (None, args.category) and "category" not in args.clear:
            self.record("apply", "conflict")
            return Stop("clarify", "本次商品品类与已保存的方案不同。要重新选购，还是继续原品类？")
        await self.shop.update_needs(Search(reset=True, display_limit=None))
        saved_plan.restore(self.shop.context, base)
        result = await self.shop.catalog(args.model_copy(update={"reset": False, "saved_plan_reference": None}))
        effective = saved_plan.extract(self.shop.context)
        inherited = [k for k in base if effective.get(k) == base[k]]
        changed = [k for k in effective if k not in inherited]
        removed = [k for k in base if k not in effective]
        self.card = dict(operation="apply", version=plan["version"], conditions=effective,
                         inherited=inherited, changed=changed, removed=removed)
        self.record("apply", "applied", inherited=len(inherited), changed=len(changed), removed=len(removed))
        self.shop.locked_needs = self.shop.needs()
        return result
