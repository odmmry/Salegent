"""按需读取顾客确认的长期方案。模型可以请求展示或复用条件，不能写入或删除。"""

import asyncio
import re
from copy import deepcopy
from dataclasses import replace
from typing import Literal

from pydantic import Field

from app.infrastructure import observability as obs
from app.memory import saved_plan
from app.runtime.loop import Arguments, Feedback, Stop, Tool
from app.shopping.schemas import Search, Selection, requested_count
from app.shopping.shortlist import RankedPool


class PlanSearch(Search):
    saved_plan_reference: str | None = Field(
        None,
        min_length=2,
        max_length=160,
        description="仅当本轮要求重新加载长期存档，摘录本轮相关原话，如「按我保存的方案」。沿用当前对话、改预算、换款均省略。",
    )


class RankingProbe(PlanSearch):
    # 顾客只要求展示一个，内部仍取两款以检查平局。
    @property
    def limit(self):
        return 2


class DraftSearch(PlanSearch):
    save_reference: str | None = Field(
        None,
        min_length=2,
        max_length=160,
        description="本轮同时要求推荐与保存新条件时，摘录要求保存的原话。显示待确认卡，不会自动保存。",
    )


class Resume(Arguments):
    reference: str = Field(min_length=2, max_length=160, description="摘录本轮要求使用长期方案选品的原话")
    budget_yuan: int | None = Field(None, ge=0, description="本次明确修改的总价上限。沿用存档请省略")

    show_original: bool = Field(False, description="还要求核对原条件时为 true，同时展示未改动的原存档。")
    follow_up: Literal["compare", "independent", "preview"] | None = Field(
        None,
        description="首选之外，顾客明确提出但尚未完成的下一件事：再作比较、另起选购、预览加购。没有就省略，不会自动执行。",
    )


def plan_quote(quote):
    return len(quote.strip()) >= 2 and bool(
        re.search(
            r"保存|存档|存过|存的|存了|存下|方案|档案|偏好|以前|之前|原来|原本|原有|老规矩|上次|账号|记录|记住",
            quote,
        )
    )


def withdraws_permission(text):
    """明确收回授权时不能用亲友的独立需求覆盖。"""
    return bool(
        re.search(
            r"(?:撤回|撤销|取消|收回|不再|拒绝|终止|没有|停止|不予)[^。；！？]{0,16}授权|"
            r"授权[^。；！？]{0,8}(?:撤回|撤销|取消|收回|作废|失效|终止)|"
            r"(?:撤回|撤销|取消|收回|停止|禁止)[^。；！？]{0,8}(?:查档|读取|查看|调用|用存档|用方案)",
            re.sub(r"\s+", "", text),
        )
    )


def refuses_read(text):
    """不把否定句中的截断引文当成授权；禁止改写和禁止读取分开。"""
    text = re.sub(r"\s+", "", text)
    if re.search(
        r"(?:请勿|切勿|勿|禁止|不授权|不准|不许|不希望|严禁)(?:再|直接|擅自|随意)?(?:查|读|访问|调|用|看|获取|加载|打开|使|碰|取|翻)|(?:存档|方案|档案)[^。；！？]{0,8}(?:请勿|切勿|勿|禁止)(?:查|读|访问|调|用|看|获取|加载|打开|使|碰|取|翻)",
        text,
    ):
        return True
    if withdraws_permission(text) or re.search(
        r"(?:别|不允许|不要|不准)(?:再)?(?:调取|调阅|翻阅|使用|取出|检索|碰|访问)[^。；！？]{0,12}(?:存档|档案|方案|偏好)|(?:存档|方案|档案)[^。；！？]{0,6}(?:先别|不要|不准|别)(?:再)?(?:使用|打开|调取|调阅|访问|碰|读|看|查)",
        text,
    ):
        return True
    # 标点后另起的“不用改条件”“别用别人的”不应否定使用本人存档。
    if re.search(
        r"(?:存档|保存的|存的|方案|档案|那套)[，,、](?:这次|先|暂时|请){0,2}"
        r"(?:别|不要|不许|不准|暂不|先不|不)(?:再)?(?:读|查|看|套用|调用|恢复|访问|打开|加载|用(?!改|管|动|存|别人的|别人|调整|覆盖|修改))",
        text,
    ):
        return True
    return bool(
        re.search(
            r"(?:存档|保存的|存的|存过的|方案|偏好|档案|原来那套|上次那套)[^，。？！；,]{0,10}"
            r"(?:不要|别|不用|无需|不想|不必|不可|不准|不再|不许|不)(?:再|去|帮我|给我)?(?:用|看|查|读|套用|沿用|参考|载入|恢复|调用|调出|打开|加载|访问|按|照搬|考虑)|"
            r"(?:不要|别|不用|无需|不想|不必|不准|不能|不再|不许|不)(?:再|去|帮我|给我)?"
            r"(?:用|看|查|读|套用|沿用|参考|载入|恢复|调用|调出|打开|加载|访问|按|照搬|考虑)[^，。？！；]{0,16}"
            r"(?:存档|保存|存过|存的|档案|方案|历史偏好|以前的|上次的)|(?:忽略|跳过)(?:我的|之前的)?(?:存档|已保存|旧方案)",
            text,
        )
    )


def wants_save(text, quote):
    return (
        len(quote) >= 2
        and quote in text
        and bool(re.search(r"存|记住|记下|留着|留作", quote))
        and not re.search(
            r"(?:不要|别|不必|不用|无需|不想|先不|暂不|不)(?:再|帮我|给我)?(?:保存|存|记|覆盖|修改)|取消保存",
            text,
        )
    )


class MemoryRequest(Arguments):
    action: Literal["view", "save", "forget"] = Field(
        description="查看已保存方案、请求确认保存当前条件、请求确认删除已保存方案。不会直接写入。"
    )


async def unique_choice(shop, base):
    preferences = base["preferences"]
    # 逐项比较前两名，SKU 排序只用于稳定展示，不可作为顾客的平局判据。
    probe = RankedPool(shop.attributes.fields(base["category"]), preferences, limit=2, diversity="none")
    probe.add(shop.candidates, shop.models)
    pair = probe.lane.variants
    if (
        shop.partial_catalog
        or not shop.ranking
        or not pair
        or shop.ranking["comparable"] != shop.ranking["matched"]
        or len(pair) != min(2, shop.ranking["comparable"])
        or len(pair) == 2
        and pair[0][0] == pair[1][0]
    ):
        shop.candidates.clear()
        shop.models.clear()
        shop.ranking = None
        return Stop("clarify", "存在并列或资料不足，不能确定唯一首选。还希望按什么条件比较？")
    shop.search = PlanSearch(**(shop.search.model_dump() | {"display_limit": 1}))
    shop.ranking["requested"] = 1
    return await shop.select(Selection(skus=list(shop.candidates)))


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
        self.shop.tools["catalog"] = replace(
            self.shop.tools["catalog"], args=PlanSearch, execute=self.search
        )
        self.shop.tools["selection_memory"] = Tool(
            MemoryRequest,
            "查看、保存、忘记长期选购方案。先用 update_needs 更新待保存的条件，保存和删除需顾客确认。用已有方案推荐走 catalog(saved_plan_reference=本轮原话)。",
            self.manage,
            available=lambda: not self.shop.candidates and not self.card,
        )

        if not self.shop.open_planning:
            return
        self.shop.tools["catalog"] = replace(self.shop.tools["catalog"], args=DraftSearch)
        self.shop.tools["selection_memory"] = replace(
            self.shop.tools["selection_memory"],
            description="只有单独查看条件或申请保存、删除才调用。要求查看并选品时只调 recommend_saved(show_original=true)。",
        )
        self.shop.tools["recommend_saved"] = Tool(
            Resume,
            "按本人长期方案从最新目录选出一款，可临时改预算。已存的门槛和全部排序自动恢复。跨设备、记不清参数也能用。仅查看条件请用 selection_memory。",
            self.recommend,
            repair_args=True,
            available=lambda: (
                not (
                    self.shop.candidates
                    or self.card
                    or self.shop.locked_needs
                    or self.shop.failed_constraints
                )
            ),
        )
        if self.shop.separate_tasks:
            from app.tools.recipients import RecipientPlanner

            RecipientPlanner(self).attach()
            if self.shop.revise_plans:
                from app.tools.revision import RevisePlan

                RevisePlan(self).attach()
            return
        self.shop.prompt += (
            "区分查看、沿用和保存。明确要求用已保存的方案选一款（含本次临时改预算）优先 recommend_saved，不要反复 view 或重问存档的数值。"
            "同时要求看原条件，传 show_original=true。提到其他任务，用 follow_up 标明未完成的一件。需要新推荐并保存时，用 catalog 同时传 save_reference、条件和完整 preferences，"
            "最高优先级在前，同分才比较的价格也要列入。只保存条件先 update_needs 再 selection_memory。"
            "处理不同对象的选购要重置临时条件，不能覆盖存档。用户只禁止改写不等于禁止读取。"
        )

    async def recommend(self, args: Resume):
        shop = self.shop
        quote = args.reference.strip()
        if not plan_quote(quote) or quote not in shop.question or refuses_read(shop.question):
            return Feedback(
                "clarify", "needs_permission", {"guidance": "只有本轮明确要求沿用存档时才可读取，请确认。"}
            )
        if shop.candidates or self.card or shop.locked_needs or shop.failed_constraints:
            return Stop("clarify", "请确认是否要重新从保存的方案开始。")
        if (requested_count(shop.question) or 1) > 1:
            return Feedback(
                "clarify", "no_selection", {"guidance": "多选请用 catalog 指定展示数量与存档原话。"}
            )
        plan = await self.load()
        if not plan:
            return Stop("empty", "当前账号没有有效的已保存方案。你希望按什么条件挑选？")
        base = plan["conditions"]
        if shop.revise_plans:
            from app.tools.revision import (
                ask,
                may_save,
                needs_cap,
                unknown_amount,
                unlimited,
                wants_new_cap,
            )

            if (
                (
                    args.budget_yuan is None
                    and needs_cap(shop.question)
                    and "budget_yuan" not in base
                    and not (shop.check_missing and unlimited(shop.question))
                )
                or (
                    shop.check_missing
                    and args.budget_yuan is None
                    and not unlimited(shop.question)
                    and (
                        "budget_yuan" not in base
                        and base.get("preferences")
                        or wants_new_cap(shop.question)
                    )
                )
                or unknown_amount(shop.question)
                and "预算" in shop.question
            ):
                return ask(self, plan, may_save(shop.question), True)
        preferences = base.get("preferences")
        if not base.get("category") or not preferences:
            return Feedback(
                "clarify",
                "no_selection",
                {
                    "conditions": base,
                    "guidance": "没有完整数值排序，请根据顾客需求用 catalog 并引用本轮存档原话，缺条件先追问。",
                },
            )
        # 排序只取自顾客确认的存档。让已有目录逻辑处理属性校验、分页和库存变化。
        result = await self.search(
            RankingProbe(
                display_limit=2,
                diversity="none",
                saved_plan_reference=quote,
                budget_yuan=args.budget_yuan,
                preferences=preferences,
                rank_quote=quote,
            )
        )
        if not isinstance(result, dict):
            return result
        selection = await unique_choice(self.shop, base)
        if not isinstance(selection, Stop) or selection.reason != "answered":
            return selection
        if args.show_original:
            self.card = {"operation": "view", "version": plan["version"], "conditions": base}
            self.record("view", "preview")
        note = "本次重新核对了商品，原方案未改动。"
        if args.budget_yuan is not None:
            note = f"本次按 {args.budget_yuan} 元上限重新筛选，原方案未改动。"
        pending = {
            "compare": "还要继续比较，请告诉我想对比哪一款。",
            "independent": "另一个选购需求还未处理。要单独开始吗？",
            "preview": "加购预览尚未生成。确认要看这款的预览吗？",
        }
        if args.follow_up:
            note += pending[args.follow_up]
            if shop.check_handoff:
                shop.context.next_choice = args.follow_up
        return Stop("answered", selection.answer + "\n" + note)

    async def save_example(self, current):
        """展示过商品后补充要求并申请保存，让用户看到新条件实际会选出什么。"""
        shop = self.shop
        if not (
            shop.check_handoff
            and shop.open_planning
            and not shop.candidates
            and current.get("category")
            and current.get("preferences")
            and shop.context.cards
            and not shop.failed_constraints
            and not shop.locked_needs
            and not shop.action
            and not shop.partial_catalog
            and not re.search(
                r"只存|只保存|不用再|不要再|别再|先别|不用推荐|不推荐|不要推荐|仅保存", shop.question
            )
        ):
            return None
        match = re.search(r"保存|存下|存好|记住|记下|留作|帮我存|存起来", shop.question)
        if not match or not wants_save(shop.question, match.group()):
            return None
        result = await shop.catalog(
            RankingProbe(
                display_limit=2,
                diversity="none",
                rank_quote=match.group(),
                preferences=current["preferences"],
            )
        )
        if not isinstance(result, dict) or saved_plan.extract(shop.context) != current:
            return None
        answer = await unique_choice(self.shop, current)
        return answer.answer if isinstance(answer, Stop) and answer.reason == "answered" else None

    async def load(self):
        if self.guard is None:
            owner = await self.get_owner()
            self.plan = await asyncio.to_thread(saved_plan.update, self.sessions, owner)
            self.guard = (owner, self.plan["version"] if self.plan else None)
        return self.plan

    def record(self, action, outcome, **details):
        obs.event("plan_memory", operation=action, outcome=outcome, **details)

    async def manage(self, args):
        if self.shop.open_planning and refuses_read(self.shop.question):
            return Stop("clarify", "本次不读取已保存的方案，请说明这次的要求。")
        if self.shop.revise_plans and args.action == "save" and self.shop.context.recipients:
            task = self.shop.context.recipients.get("本人")
            q = self.shop.question
            if (
                not task
                or not re.search(r"本人|自己的|我的|我这|我那|我刚", q)
                or not re.search("保存|帮我存|存下|记住|存起来|长期存", q)
                or re.search(
                    r"(?:我的|本人|我这|自己的)[^，。！？]{0,8}(?:不存|别存|不用存|不要保存|不保存|不用保存)",
                    q,
                )
            ):
                return Stop("clarify", "请确认是否只将本人这份条件长期保存。亲友条件不会写入存档。")
            plan = await self.load()
            if task["version"] and (not plan or task["version"] != plan["version"]):
                return Stop("clarify", "原方案已变化，请重新核实本人条件。")
            # 只投影本人的条件供签名快照确认，不改写其他人的任务。
            saved_plan.restore(self.shop.context, deepcopy(task["rules"]))
            self.card = {
                "operation": "save",
                "version": plan["version"] if plan else None,
                "conditions": plan["conditions"] if plan else {},
            }
            self.record("save", "preview")
            return Stop("preview", "请核对本人的选购条件，确认后才会保存。其他人的任务保持独立。")
        current = saved_plan.extract(self.shop.context)
        if self.shop.check_handoff and args.action == "save" and saved_plan.incomplete(self.shop.context):
            return Stop("clarify", saved_plan.INCOMPLETE)
        if args.action == "save" and not current:
            return Stop("clarify", "当前还没有可保存的筛选条件。可以先告诉我预算、品类或配置要求。")
        plan = await self.load()
        if not plan and args.action != "save":
            self.record(args.action, "missing")
            return Stop("empty", "当前账号没有有效的已保存方案。")
        self.card = {
            "operation": args.action,
            "version": plan["version"] if plan else None,
            "conditions": plan["conditions"] if plan else {},
        }
        if self.shop.revise_plans and self.shop.check_missing and args.action == "view" and plan:
            from app.tools.revision import ask, unlimited, wants_new_cap

            q = self.shop.question
            if not unlimited(q) and (
                "budget_yuan" not in plan["conditions"]
                and plan["conditions"].get("preferences")
                or wants_new_cap(q)
                and not re.search(r"\d", q)
            ):
                return ask(self, plan, False, False)
        self.record(args.action, "preview")
        if args.action == "save":
            example = await self.save_example(current)
            text = "请核对下方列出的条件。确认后仅保存这些条件，有效期 30 天。"
            if example:
                text = example + "\n商品只是按当前条件重新筛选的示例，不锁定价格和库存。" + text
            return Stop("preview", text)
        if args.action == "forget":
            return Stop("preview", "确认删除这份方案吗？删除后将开启新对话，已有聊天记录仍按原期限保留。")
        return Stop("answered", "这是你保存的选购方案。本次对话的临时变化不影响它。")

    async def search(self, args: PlanSearch):
        draft = getattr(args, "save_reference", None)
        if draft is not None:
            if (
                args.saved_plan_reference
                or args.inspect_only
                or self.card
                or not wants_save(self.shop.question, draft.strip())
            ):
                return Feedback(
                    "clarify",
                    "needs_permission",
                    {"guidance": "只在本轮明确要求保存新条件时引用原话。临时使用旧方案不能同时保存。"},
                )
            result = await self.shop.catalog(args)
            if isinstance(result, dict) and self.shop.candidates and not self.shop.partial_catalog:
                pending = await self.manage(MemoryRequest(action="save"))
                if self.shop.check_handoff and pending.reason == "clarify":
                    return pending
            return result
        if args.saved_plan_reference is None:
            return await self.shop.catalog(args)
        if self.shop.open_planning and refuses_read(self.shop.question):
            return Stop("clarify", "本次不读取已保存的方案，请说明这次的要求。")
        # 接受本轮原话中的片段，不允许从聊天摘要、历史按钮操作或系统消息借用指令。
        quote = args.saved_plan_reference.strip()
        if (
            len(quote) < 2
            or quote not in self.shop.question
            or (self.shop.open_planning and not plan_quote(quote))
        ):
            self.record("apply", "unbound")
            return Feedback(
                "clarify",
                "needs_permission",
                {
                    "applied": self.shop.needs(),
                    "guidance": "未在本轮找到该原话，未读取存档。以最新需求为准。更改当前条件请省略 saved_plan_reference 再查 catalog。",
                },
            )
        if args.inspect_only or self.shop.failed_constraints or self.shop.locked_needs or self.card:
            return Stop("clarify", "请在新对话中单独使用已保存的方案，以免覆盖正在核对的条件。")
        plan = await self.load()
        if not plan:
            self.record("apply", "missing")
            if self.shop.needs():
                return Feedback(
                    "clarify",
                    "needs_permission",
                    {
                        "applied": self.shop.needs(),
                        "guidance": "长期存档不存在。当前任务仍在，若用户是改当前条件，请省略 saved_plan_reference 再查 catalog。若明确要求读取存档，说明没有存档。",
                    },
                )
            return Stop("empty", "当前账号没有有效的已保存方案。可以告诉我这次的预算和用途吗？")

        # 明确指定已保存方案时从其快照开始，本轮增删由既有需求校验逻辑处理。
        # 旧商品序号、预览和换款记录不跨选购任务复用。保留独立的订单上下文。
        base = plan["conditions"]
        if (
            args.category
            and base.get("category") not in (None, args.category)
            and "category" not in args.clear
        ):
            self.record("apply", "conflict")
            return Stop("clarify", "本次商品品类与已保存的方案不同。要重新选购，还是继续原品类？")
        if self.shop.open_planning:
            # 只暂存本次选购可变状态。会话对象也由外层持有，失败时必须原地恢复。
            before = deepcopy(vars(self.shop.context))
            transient = {
                k: deepcopy(getattr(self.shop, k))
                for k in (
                    "recent",
                    "cards",
                    "candidates",
                    "models",
                    "ranking",
                    "evidence",
                    "app_gap",
                    "action",
                    "offer_alternatives",
                    "adjustments",
                    "review_scope",
                    "search",
                    "failed_constraints",
                    "empty_snapshot",
                )
            }
        await self.shop.update_needs(Search(reset=True, display_limit=None))
        saved_plan.restore(self.shop.context, base)
        result = await self.shop.catalog(
            args.model_copy(update={"reset": False, "saved_plan_reference": None})
        )
        if self.shop.open_planning and isinstance(result, Feedback) and result.reason == "clarify":
            vars(self.shop.context).update(before)
            vars(self.shop).update(transient)
            self.record("apply", "conflict")
            return replace(result, facts={**result.facts, "applied": self.shop.needs()})
        effective = saved_plan.extract(self.shop.context)
        inherited = [k for k in base if effective.get(k) == base[k]]
        changed = [k for k in effective if k not in inherited]
        removed = [k for k in base if k not in effective]
        self.card = {
            "operation": "apply",
            "version": plan["version"],
            "conditions": effective,
            "inherited": inherited,
            "changed": changed,
            "removed": removed,
        }
        self.record(
            "apply", "applied", inherited=len(inherited), changed=len(changed), removed=len(removed)
        )
        self.shop.locked_needs = self.shop.needs()
        return result
