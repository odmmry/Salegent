"""核对模型从原清单或完整小目录中提交的选择，验证程序不代选商品。"""

from dataclasses import replace
from decimal import Decimal
from typing import Literal

from pydantic import Field

from app.runtime.loop import Arguments, Feedback, Stop, Tool, compact_schema
from app.shopping.attributes import Preference, SchemaRequest
from app.shopping.pair import passes
from app.shopping.schemas import Cutoff, Selection, Search
from app.shopping.values import NUMERIC, numeric
from app.shopping.filters import violations

HINT = """原清单与最近单独查看的商品分开。涉及数值取舍并且只选一个时，先 review_options 取全候选，再 decide_shortlist 自主选，预算及门槛放到后一步。原来几个里选用 original；明确重新看同品类全店用 category。不要把这个问题当成排名或只查一个序号。仅查询原卡片现价库存用 catalog(inspect_only=true) 后 show_products。另换品类、普通浏览或明确要排行榜时用 catalog。没选定购买对象先询问，实测依据不足时不推测。"""


class Review(Arguments):
    scope: Literal["original", "category"] = Field(
        description="original 核对原三款；category 重新查看同一品类全店候选。"
    )


class Requirement(Cutoff):
    field: str = Field(pattern=r"^[a-z][a-z0-9_]{0,47}$")


class Rules(Arguments):
    budget_yuan: int | None = Field(None, ge=0, description="含等号的总价上限，沿用未改预算。无预算时省略")
    limits: list[Requirement] = Field(
        default_factory=list, max_length=5, description="其他硬门槛，严格小于用 lt"
    )
    priorities: list[Preference] = Field(
        min_length=1, max_length=4, description="按先后排序的数值偏好。价格用 price"
    )


class Decision(Rules):
    eligible_skus: list[str] = Field(max_length=12, description="有货且符合全部门槛的候选 SKU，逐一核对")
    sku: str | None = Field(None, description="你选择的唯一 SKU。无合格款时省略")


def enabled(shop):
    ctx = shop.context
    return (
        shop.group_decisions
        and (
            len(shop.recent) == 3
            or (len(shop.recent) == 1 and ctx.cards and ctx.cards[0].get("recommended_at_display"))
        )
        and len(set(shop.recent)) == len(shop.recent)
        and [x.get("sku") for x in ctx.cards] == shop.recent
        and len({x.get("category") for x in ctx.cards}) == 1
        and ctx.cards[0].get("category")
        and not (
            shop.page
            or shop.confirmed_search
            or ctx.pending_reads
            or ctx.offer
            or ctx.adjustments
            or ctx.requirements.get("must")
            or ctx.requirements.get("software")
            or ctx.requirements.get("also_required")
        )
    )


def ready(shop):
    return bool(
        enabled(shop)
        and not shop.partial_catalog
        and not shop.ranking
        and (
            shop.review_scope == "category"
            and 2 <= len(shop.candidates) <= 12
            or len(shop.recent) == 3
            and shop.search.inspect_only
            and set(shop.recent) == set(shop.candidates)
        )
        and all(c["category"] == shop.context.cards[0]["category"] for c in shop.candidates.values())
    )


async def instructions(shop):
    category = shop.context.cards[0]["category"]
    if category not in shop.attributes.schemas:
        await shop.attributes.describe(SchemaRequest(category=category))
    return dict(
        fields={
            k: [f["label"], f.get("unit", "")]
            for k, f in shop.attributes.fields(category).items()
            if f["dataType"] in NUMERIC
        },
        guidance="只要从原清单推荐一款，用 decide_shortlist 独立选，不要依次序猜。仅核价或指定序号查看用 show_products。",
    )


class Stage(Preference):
    best: float = Field(allow_inf_nan=False)
    remaining: list[str] = Field(min_length=1, max_length=12)


class DetailedDecision(Decision):
    stages: list[Stage] | None = Field(
        None,
        max_length=4,
        description="每个偏好分别列最优值 best 和全部并列 SKU。下一项只看前一步留下的商品。",
    )


def decision_view(shop, spec):
    if shop.review_scope != "category":
        spec["function"]["parameters"] = compact_schema(Decision.model_json_schema())
    else:
        params = spec["function"]["parameters"]
        props = params["properties"]
        props["sku"] = props.pop("sku")
        props["stages"] = {
            "type": "array",
            "items": {"$ref": "#/$defs/Stage"},
            "description": "按偏好逐级比较。写最优值和全部并列者，下一项只在其中选。即使只剩一项也写全。",
        }
        params["required"].append("stages")
    return spec


def supports_plan(shop):
    # 已有总价上限时，重选可能需要用户主动改预算。保留能区分预算变化与原范围复核的完整流程。
    return shop.shopping_plans and shop.context.budget is None


def install(shop, tools):
    if not shop.group_decisions:
        return ""
    if not enabled(shop):
        if shop.context.requirements.get("preferences") and shop.context.category:
            return "沿用排序和筛选时只传变化。catalog 自动查有货项，勿构造库存过滤字段。rank_quote 只能引用本轮原话，沿用旧偏好时省略。"
        return ""
    tools["catalog"] = replace(
        tools["catalog"],
        description="查某个序号用 inspect_only。搜索新品、改品类、要排序列表用 catalog。自动排除无货项，别编库存过滤字段。单一最值可用 rank_quote，原话必须来自本轮。多条件只选一件时 review_options 已含字段和现价。",
    )
    tools["get_product_schema"] = replace(
        tools["get_product_schema"],
        description="查询品类字段供 catalog 使用。review_options 自带字段定义，不需要先查询。",
    )
    tools["review_options"] = Tool(
        Review,
        "顾客在原清单或全店同一品类中按多重标准挑一个时，读取最新库存与所有候选。不预排，支持同分后比较下一项。只看指定序号用 catalog。",
        lambda args: review(shop, args),
        available=lambda: not shop.candidates and not shop.failed_constraints,
        repair_args=True,
    )
    tools["decide_shortlist"] = Tool(
        DetailedDecision,
        "提交你的合格集合、完整规则和唯一推荐。价格上限含等号，数值条件限可核实属性，偏好依次打破平局。",
        lambda args: decide(shop, args),
        available=lambda: ready(shop),
        repair_args=True,
        schema_view=lambda spec: decision_view(shop, spec),
    )
    if supports_plan(shop):
        from app.shopping.plans import install_actions

        return install_actions(shop, tools)
    return (
        HINT
        + " 单一指标的全店排名可交给 catalog。多个指标只选一款，尤其平局还要换指标时，优先 review_options。库存自动核验。"
    )


async def review(shop, args):
    if not enabled(shop) or shop.failed_constraints or shop.choice_lock is not None:
        return Feedback("clarify", "needs_permission", dict(guidance="请先确认当前选购范围。"))
    if args.scope == "original":
        if len(shop.recent) != 3:
            return Feedback("clarify", "no_selection", dict(guidance="没有完整原清单，请先确认商品。"))
        data = await shop.catalog(Search(inspect_only=True, display_limit=3))
    else:
        # 独立只读查询，沿用商城的分页和截断检测。查询过程中不碰原清单或顾客条件。
        from app.tools.catalog import Shopping

        probe = Shopping(shop.client, False, None, [])
        probe.attributes.schemas = shop.attributes.schemas
        data = await probe.catalog(Search(category=shop.context.cards[0]["category"], display_limit=1))
        if not isinstance(data, dict):
            return data
        if "scope" in data or probe.partial_catalog or not 2 <= len(probe.candidates) <= 12:
            return Feedback(
                "clarify",
                "no_selection",
                dict(guidance="未取得完整的小候选集，请用 catalog 按顾客要求检索。"),
            )
        shop.attributes.schemas = probe.attributes.schemas
        shop.candidates, shop.models, shop.search = probe.candidates, probe.models, probe.search
        shop.review_scope = "category"
    if not isinstance(data, dict):
        return data
    if not ready(shop):
        shop.candidates.clear()
        shop.models.clear()
        return Feedback(
            "clarify", "no_selection", dict(guidance="无法完整核实原清单，请确认是否重新挑选。")
        )
    shop.review_scope = args.scope
    return dict(
        products=data["products"],
        scope=args.scope,
        applied=shop.needs(),
        fields=(await instructions(shop))["fields"],
        guidance="根据最新价格和库存，用 decide_shortlist 提交所有硬条件、合格集合与偏好，独立选择一款。缺货不合格。",
    )


def remember(shop, args, conditions):
    # 确认保存时需要保留排序顺序，不能只留下门槛。此处只改当前会话。
    if shop.signed_in and shop.open_planning:
        shop.context.requirements["preferences"] = [p.model_dump() for p in args.priorities]
    if args.budget_yuan is not None:
        shop.context.budget = args.budget_yuan
    if conditions:
        shop.context.requirements["filters"] = conditions
    if shop.review_scope == "category" and len(shop.context.cards) == 1:
        shop.context.cards[0]["recommended_at_display"] = True


def conflict(msg):
    return Feedback("clarify", "invalid_selection", dict(guidance=msg))


async def evaluate_rules(shop, args: Rules):
    """两种决策方式共用同一套条件校验，计算每个合格 SKU 的排序键。"""
    fields = shop.attributes.fields(shop.context.cards[0]["category"])
    order = [p.field for p in args.priorities]
    keys = list(dict.fromkeys(["price", *order, *(r.field for r in args.limits)]))
    if len(set(order)) != len(order) or len(keys) > 5:
        return conflict("偏好不可重复，最多使用五个决定字段。")
    ctx = shop.context
    if ctx.budget is not None and args.budget_yuan is not None and args.budget_yuan > ctx.budget:
        return conflict("不能直接放宽原预算。若用户已经修改要求，请先更新选购条件。")
    conditions = list(ctx.requirements.get("filters", []))
    for limit in args.limits:
        if limit.field not in fields or fields[limit.field]["dataType"] not in NUMERIC:
            return conflict("额外门槛只能使用品类数值属性。")
        entry = dict(field=limit.field, operator=limit.op, value=limit.value)
        if entry not in conditions:
            conditions.append(entry)
    if conditions and isinstance(
        await shop.attributes.validate(shop.context.cards[0]["category"], conditions), Feedback
    ):
        return conflict("硬条件冲突，请先核对要调整的条件。")
    eligible = {}
    for sku, product in shop.candidates.items():
        if product["stock"] <= 0:
            continue
        if sku in ctx.excluded_skus or ctx.requirements.get("brand") not in (None, product.get("brand")):
            continue
        variant = dict(totalFen=round(product["yuan"] * 100), attributes=product["specs"])
        if violations(shop.needs(), variant, fields) != {}:
            continue
        values = {"price": product["yuan"]}
        if args.budget_yuan is not None and values["price"] > args.budget_yuan:
            continue
        for k in keys[1:]:
            kind = fields.get(k, {}).get("dataType")
            value = numeric(product["specs"].get(k), kind) if kind in NUMERIC else None
            if value is None:
                return conflict("缺少可比较数值，请确认不确定的要求，不能按缺失值淘汰。")
            values[k] = value
        if all(passes(Decimal(str(values[x.field])), x) for x in args.limits):
            eligible[sku] = tuple(
                values[p.field] * (1 if p.direction == "min" else -1) for p in args.priorities
            )
    return keys, conditions, eligible


async def decide(shop, args):
    if not ready(shop):
        return conflict("原商品未全部核实，不能从其中推荐。")
    rules = args.model_dump(exclude={"eligible_skus", "sku", "stages"})
    if shop.choice_lock is not None and shop.choice_lock != rules:
        return conflict("不能通过更改条件来修正结果。")
    result = await evaluate_rules(shop, args)
    if isinstance(result, Feedback):
        return result
    keys, conditions, eligible = result
    shop.choice_lock = rules
    if sorted(args.eligible_skus) != sorted(eligible):
        return conflict("逐项核对现价、库存及上限的等号，重算合格集合，再提交决定。")
    if not eligible:
        if args.sku is not None:
            return conflict("合格集合为空时不可推荐。")
        return Stop("empty", "当前候选中没有同时满足条件且有货的商品。要调整条件吗？")
    if shop.review_scope == "category" and isinstance(args, DetailedDecision):
        pending = set(eligible)
        if not args.stages or len(args.stages) != len(args.priorities):
            return conflict("请为每一项偏好分别列出最优值和全部同分者。")
        for i, (rule, stage) in enumerate(zip(args.priorities, args.stages, strict=True)):
            optimum = min(eligible[k][i] for k in pending)
            pending = {k for k in pending if eligible[k][i] == optimum}
            if (
                stage.field != rule.field
                or stage.direction != rule.direction
                or stage.best != (optimum if rule.direction == "min" else -optimum)
                or sorted(stage.remaining) != sorted(pending)
            ):
                return conflict(f"第{i + 1}项偏好的最优值或同分清单不一致，请在上步留下的商品中重算。")
    if args.sku not in eligible or any(score < eligible[args.sku] for score in eligible.values()):
        return conflict("所选商品不符合门槛或偏好顺序，请按已提交的规则重算。")
    if sum(score == eligible[args.sku] for score in eligible.values()) > 1:
        return Stop("clarify", "按已有偏好仍有多款并列。你希望再比较哪个指标？")
    return await present(shop, args, args.sku, keys, conditions)


async def present(shop, args, sku, keys, conditions):
    from app.tools.display import select

    result = await select(shop, Selection(skus=[sku], focus=keys))
    if not isinstance(result, Stop) or result.reason != "answered":
        return result
    remember(shop, args, conditions)
    fields = shop.attributes.fields(shop.context.cards[0]["category"])
    labels = ["价格" if p.field == "price" else fields[p.field]["label"] for p in args.priorities]
    prefix = "从本品类候选中按" if shop.review_scope == "category" else "从原清单中按"
    return Stop("answered", prefix + "、".join(labels) + "的偏好，建议选这款。\n" + result.answer)
