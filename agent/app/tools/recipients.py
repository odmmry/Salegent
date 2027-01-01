"""按购买对象分开计算选购结果。每个对象有独立需求，只有本人能指定长期方案。"""

import re
from dataclasses import replace
from typing import Literal

from pydantic import Field

from app.memory import saved_plan
from app.runtime.loop import Arguments, Feedback, Stop, Tool
from app.shopping.attributes import AttributeFilter, SchemaRequest
from app.shopping.schemas import Search
from app.tools import display
from app.tools.memory import (
    PlanMemory,
    RankingProbe,
    plan_quote,
    refuses_read,
    unique_choice,
    withdraws_permission,
)


class Pick(Arguments):
    person: str = Field(
        min_length=1,
        max_length=12,
        pattern=r"^[\u4e00-\u9fffA-Za-z]{1,12}$",
        description="本人 或 用户说的关系称呼，如妈妈。两个对象必须分开",
    )
    source: Literal["saved", "new", "resume"] = Field(
        description="saved 读取本人存档，new 独立选购，resume 只修改或重查该对象的会话条件"
    )
    reference: str | None = Field(
        None, max_length=160, description="saved 必填，摘录本轮要求沿用存档的连续原话"
    )
    category: str | None = Field(None, max_length=60, description="new 必填，品类中文名或目录 ID")
    budget_yuan: int | None = Field(None, ge=0, le=1000000, description="只填该对象本次明确的预算上限")
    field: str | None = Field(
        None, max_length=60, description="new 必填，最便宜用 price，也可填数值属性中文名或字段 ID"
    )
    direction: Literal["min", "max"] | None = None
    cheaper_on_tie: bool = False
    filters: list[AttributeFilter] | None = Field(
        None, max_length=8, description="仅 new 的额外硬门槛，须先核对目录字段"
    )


class Picks(Arguments):
    tasks: list[Pick] = Field(
        min_length=1, max_length=3, description="本轮要查询的对象，每人一项，各自取唯一首选。"
    )


def key(name):
    return "本人" if name in {"本人", "自己", "我", "我自己", "用户", "用户本人"} else name


def scoped_permission(text, quote, others):
    """只把明确另起的亲友需求排除在本人授权之外，模糊的后置否定仍优先。"""
    if withdraws_permission(text):
        return False
    if not quote or quote not in text or not plan_quote(quote) or refuses_read(quote):
        return False
    if not refuses_read(text):
        return True
    # 本人一段仍须包含完整引用。亲友段落里出现本人撤回，不能通过截断引用绕过。
    for other in sorted(others):
        boundary = re.search(
            r"[，,。；;！？!?](?:另外|还有|再|顺便|同时|然后|以及|也|请|帮|给|替|我|的|想|是|要|\s)*"
            + re.escape(other),
            text,
        )
        if other == "另购":
            boundary = re.search(r"[，,。；;！？!?]另外[，,]?[^。；！？]{0,10}单独", text)
        if not boundary:
            continue
        own, tail = text[: boundary.start()], text[boundary.end() :]
        if quote not in own or refuses_read(own) or not re.search(r"按|用|查|照|调|沿|根据|参考", own):
            continue
        if re.search(
            r"(?:我也不|我也别|本人不|也不要|我不想|我也先不|改主意|算了|不许|不准|不再|禁止|别读|别查|别看|不要读|不要查|不要看|撤销|撤回|取消|作废|不要再|不要访问)",
            tail,
        ):
            continue
        if re.search(r"(?:我自己|我这边|我那份|我的也|本人|都别|都不|取消|撤回|任何|整个|全部)", tail):
            continue
        if re.search(
            r"(?:不用|别用|不沿用|不套用|不要用|不参考|不看|不按|不要套用|不要沿用|不能套用|别套用|不需要用|无需)[^，。；]{0,10}(?:存档|方案|条件|偏好|标准)",
            tail,
        ):
            return True
    return False


def needs_amount(text, tasks, others):
    """按语句区分金额归属，不能用另一人的上限或型号数字补缺。"""
    requested = {key(t.person): t.budget_yuan for t in tasks}
    fragments = {}
    who = "本人"
    for part in re.split(r"[，。；！？,;!?]", re.sub(r"(?<=\d)[,，](?=\d{3}(?!\d))", "", text)):
        matches = [label for label in others if label in part]
        if len(matches) == 1:
            who = matches[0]
        elif re.search("我自己|我那款|我的|我这边|我预算|本人", part):
            who = "本人"
        fragments.setdefault(who, []).append(part)
    for person, parts in fragments.items():
        if person not in requested:
            continue
        words = "，".join(parts)
        if not re.search(
            r"新预算|(?<!没)(?<!未)超预算|预算(?:临时|突然|又|现在)?(?:变了|有变|降低了|调低了|少了|改了)",
            words,
        ):
            continue
        budget = requested[person]
        if budget is None:
            return True
        if not re.search(rf"(?<![\da-zA-Z]){budget}(?!\d)|[一二两三四五六七八九十][百千]", words):
            return True
    return False


def view_requested(text):
    if re.search(r"(?:别|不用|无需|不要)(?:再)?(?:看|查|显示|展示|列出)", text):
        return False
    return bool(
        re.search(
            r"(?:看看|看一下|核对|列出|展示|查看|显示|查一下)(?:那个|一下|原来|之前|原|我|的|账号|里|保存|过|长期|存档){0,8}(?:方案|存档|原条件)|(?:方案|存档)(?:里|原来|到底|具体|都)?(?:是什么|有哪些|有啥|什么条件|怎么设)",
            text,
        )
    )


def problem(hint):
    return Feedback("clarify", "needs_permission", {"guidance": hint})


def priorities(req, schema):
    field = (
        "price"
        if req.field in {"price", "价格", "售价"}
        else next((x["key"] for x in schema["fields"] if req.field in (x["key"], x["label"])), None)
    )
    if not field or (field != "price" and not req.direction):
        return problem("先核对品类数值字段，再说明升序或降序。")
    preferences = [{"field": field, "direction": req.direction or "min"}]
    if req.cheaper_on_tie and field != "price":
        preferences.append({"field": "price", "direction": "min"})
    return preferences


class RecipientPlanner:
    def __init__(self, memory: PlanMemory):
        self.memory = memory
        self.shop = memory.shop

    def attach(self):
        shop = self.shop
        shop.recipient_plan = self.memory
        old = shop.tools["recommend_saved"]
        shop.tools["recommend_saved"] = replace(
            old,
            description="只处理本人单独使用存档选一款并可查看原条件。涉及亲友请改用 plan_picks。",
            available=lambda: not shop.context.recipients and old.available(),
        )
        shop.tools["plan_picks"] = Tool(
            Picks,
            "本人和亲友分开选品，或切回其中一人。可同时提多项，每项独立查询、比较、展示；不保存，不加购。",
            self.execute,
            repair_args=True,
            available=lambda: (
                not (
                    shop.candidates
                    or shop.failed_constraints
                    or shop.locked_needs
                    or self.memory.card
                    or shop.action
                )
            ),
        )
        shop.prompt += (
            "区分查档、应用和保存。只看原条件才用 selection_memory(view)，推荐并保存新条件用 catalog 同时提交 save_reference、筛选与完整有序偏好，不能自动保存。"
            "若出现多个购买对象，只调用一次 plan_picks，同时提交每人的任务，不要并列调用多个工具。本人用存档选品填 person=本人、source=saved、reference=本轮存档原话。亲友独立用 new，品类和属性可直接填中文。未指定人名的另一项独立选购称为另购。"
            "仅本人单独用存档推荐可用 recommend_saved。已有分人选购记录时使用 plan_picks，"
            "后续改预算或重查其中一人用 resume，其余人的条件不用重填。最便宜填 price/min，明确同分选便宜才设 cheaper_on_tie。"
            "已经完成的任务不要重复推荐。用户道谢或明确结束时简短收尾，不再追问、查库或发起预览。"
        )

    async def conditions(self, req, others):
        shop = self.shop
        who = key(req.person)
        previous = shop.context.recipients.get(who)
        if (
            who != "本人"
            and not previous
            and who not in shop.question
            and not (who == "另购" and re.search(r"另外|单独|另购", shop.question))
            and not any(who in x["content"] for x in shop.context.history if x["role"] == "user")
        ):
            return problem("亲友称呼请照抄用户原话。")
        if req.source == "new" and req.reference:
            return problem("独立选购不读存档，请移除存档引用。")
        if (
            shop.revise_plans
            and previous
            and req.source == "new"
            and re.search("照旧|不变|保留|沿用|其他不改", shop.question)
        ):
            return problem("同一购买对象保留其他条件，请用 resume 只改指定的条件。")
        patch = shop.revise_plans and req.source == "resume"
        if (
            not patch
            and req.source != "new"
            and (req.field or req.direction or req.filters or req.cheaper_on_tie)
        ):
            return problem("沿用原条件只需提交对象与临时预算，若重设排序和门槛请用 new 明确给全。")
        if req.source == "saved":
            if who != "本人" or not scoped_permission(shop.question, (req.reference or "").strip(), others):
                return problem("只有本轮明确要求用本人存档时可读取。请引用连续原话，其他人的条件需另列。")
            plan = await self.memory.load()
            if not plan:
                return problem("没有有效方案，须向本人确认选购条件。")
            rules = plan["conditions"].copy()
            version = plan["version"]
        elif req.source == "resume":
            if not previous:
                return problem("该对象没有已建立的会话条件，请明确给出新条件或本人授权。")
            version = previous.get("version")
            if version:
                if refuses_read(shop.question) or re.search(
                    r"撤销|取消授权|收回授权|不再授权|算了别|撤回|禁止读取", shop.question
                ):
                    return problem("未重新读取存档，请确认本人条件。")
                plan = await self.memory.load()
                if not plan or plan["version"] != version:
                    return problem("旧方案已变化，需重新确认。")
            rules = previous["rules"].copy()
            if patch:
                if (req.direction or req.cheaper_on_tie) and not req.field:
                    return problem("请明确要调整的排序属性。")
                if req.field:
                    schema = await shop.attributes.describe(SchemaRequest(category=rules["category"]))
                    if not isinstance(schema, dict):
                        return schema
                    prefs = priorities(req, schema)
                    if not isinstance(prefs, list):
                        return prefs
                    rules["preferences"] = prefs
                if req.filters:
                    keys = {x.field for x in req.filters}
                    rules["filters"] = [x for x in rules.get("filters", []) if x["field"] not in keys] + [
                        x.model_dump() for x in req.filters
                    ]

        else:
            if not req.category or not req.field:
                return problem("新对象需给品类和明确排序字段。不要套用其他人的条件。")
            schema = await shop.attributes.describe(SchemaRequest(category=req.category))
            if not isinstance(schema, dict):
                return schema
            preferences = priorities(req, schema)
            if not isinstance(preferences, list):
                return preferences
            rules = {"category": schema["id"], "preferences": preferences}
            if req.filters:
                rules["filters"] = [x.model_dump() for x in req.filters]
            version = None
        if not rules.get("category") or not rules.get("preferences"):
            return problem("该对象缺少品类或排序要求，需先确认。")
        if req.category and req.source != "new":
            schema = await shop.attributes.describe(SchemaRequest(category=req.category))
            if not isinstance(schema, dict) or schema["id"] != rules["category"]:
                return problem("该对象的品类不同，请确认。")
        if req.budget_yuan is not None:
            rules["budget_yuan"] = req.budget_yuan
        return {"rules": rules, "version": version}

    async def execute(self, args):
        shop = self.shop
        keys = [key(x.person) for x in args.tasks]
        if len(set(keys)) != len(keys):
            return problem("每位购买对象只能有一组条件。")
        others = (set(keys) | set(shop.context.recipients)) - {"本人"}
        if shop.revise_plans:
            from app.tools.revision import uncertain_cap

            if any(
                t.budget_yuan is not None and uncertain_cap(shop.question, t.budget_yuan)
                for t in args.tasks
            ):
                return Stop("clarify", "请确认修改的是谁的预算，新上限是多少元？原条件未变。")
        if shop.check_task_details and needs_amount(shop.question, args.tasks, others):
            return Stop("clarify", "这次是谁的预算有变化，新的上限是多少元？其他人的条件会保留。")
        pending = {}
        # 先检查整批计划，再查独立的商品目录，避免半途覆盖用户的上一组结果。
        for req, who in zip(args.tasks, keys, strict=True):
            entry = await self.conditions(req, others)
            if not isinstance(entry, dict):
                return entry
            pending[who] = entry
        staged = {}
        for who, entry in pending.items():
            child = type(shop)(shop.client, shop.signed_in, None, [])
            child.read = shop.read
            child.attributes.schemas = shop.attributes.schemas
            child.question = shop.question
            rules = entry["rules"]
            saved_plan.restore(child.context, rules)
            # 完整原话只用于已有排序器的来源校验；不会写入对象条件。
            result = await child.catalog(
                RankingProbe(
                    display_limit=2,
                    diversity="none",
                    preferences=rules["preferences"],
                    rank_quote=shop.question[:150],
                )
            )
            if not isinstance(result, dict):
                if isinstance(result, Feedback) and result.reason == "empty":
                    return Stop("clarify", f"{who}的条件暂时没有匹配商品，未更改原来的安排。需要调整哪项？")
                return result
            selection = await unique_choice(child, rules)
            if not isinstance(selection, Stop) or selection.reason != "answered":
                return selection
            staged[who] = child
        ctx = shop.context
        previous = ctx.recipients
        active = {k: v for k, v in previous.items() if k not in pending}
        active.update(pending)
        if len(active) > 3:
            return problem("本次最多保留三人的条件，请另开会话或明确新的选购范围。")
        ctx.clear_selection_artifacts()
        ctx.category = ctx.budget = None
        ctx.requirements = {}
        ctx.recipients = active
        shop.search = Search(display_limit=len(staged))
        lines = []
        for who, child in staged.items():
            item = child.cards[0]
            sku = item["sku"]
            shop.models[sku] = child.models[sku]
            if sku not in [x["sku"] for x in shop.cards]:
                shop.cards.append(item)
            rules = pending[who]["rules"]
            number = next(i + 1 for i, x in enumerate(shop.cards) if x["sku"] == sku)
            note = f"（本次上限 {rules['budget_yuan']} 元）" if "budget_yuan" in rules else ""
            lines.append(f"{who}{note}选第{number}款 {item['name']}。")
            ctx.recipients[who]["shown"] = item["name"]
            ctx.recipients[who]["sku"] = sku
            shop.task_results.append(
                {"person": who, "sku": sku, "rules": rules, "saved": bool(pending[who]["version"])}
            )
        if (
            shop.check_task_details
            and self.memory.plan
            and view_requested(shop.question)
            and pending.get("本人", {}).get("version")
        ):
            plan = self.memory.plan
            self.memory.card = {
                "operation": "view",
                "version": plan["version"],
                "conditions": plan["conditions"],
            }
            self.memory.record("view", "preview")
        display.remember_cards(shop, [])
        shop.recent = ctx.recent.copy()
        return Stop("answered", "\n".join(lines) + "\n已分别核对在售商品，未修改账号方案或购物车。")
