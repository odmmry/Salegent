"""归一化品类，验证并增量更新选购条件，保留未改动的要求。"""

from app.runtime.loop import Feedback
from app.shopping.attributes import SchemaRequest, merge_filters
from app.shopping.filters import priority_order
from app.shopping.schemas import Needs, Search


def category_id(value, data):
    """优先认目录 ID。只有标签或简称唯一匹配时才转换，未知品类不放宽为全品类。"""
    categories = data.get("categories", [])
    ids = {c["id"] for c in categories} | {g["model"]["category"] for g in data["groups"]}
    if value in ids:
        return value
    target = value.strip().casefold()
    matches = {i for i in ids if i.casefold() == target}
    for category in categories:
        label = category["label"].strip().casefold()
        if target and (target == label or len(target) >= 2 and label.startswith(target)):
            matches.add(category["id"])
    return matches.pop() if len(matches) == 1 else None


async def update_needs(shop, args: Needs):
    """只更新明确变化的字段。购物条件与订单追问、交易确认相互独立。"""
    ctx = shop.context
    if shop.locked_needs:
        # 用户刚点击确认的任务不能在同一轮被模型覆盖。
        if (
            args.reset
            or set(args.clear).intersection(shop.locked_needs)
            or any(args.model_dump(exclude_none=True).get(k, v) != v for k, v in shop.locked_needs.items())
        ):
            return Feedback(
                "clarify",
                "needs_permission",
                dict(applied=shop.needs(), guidance="保留已确认条件，未变化的字段请省略。"),
            )
    if shop.failed_constraints:
        changes = args.model_dump(exclude_none=True)
        if args.reset or any(
            k in args.clear or changes.get(k, v) != v for k, v in shop.failed_constraints.items()
        ):
            return Feedback(
                "empty" if shop.empty_snapshot is not None else "clarify",
                "needs_permission",
                dict(applied=shop.needs(), guidance="禁止自行改条件。请说明当前筛选结果并询问愿意调整哪项。"),
            )
    # 先在局部变量中组装候选条件，工具参数有误时不覆盖当前话题。
    category = args.category or (None if args.reset or "category" in args.clear else ctx.category)
    if args.category:
        schema = await shop.attributes.describe(SchemaRequest(category=category))
        if isinstance(schema, Feedback):
            return schema
        category = schema["id"]
    switching = args.reset or (ctx.category is not None and category != ctx.category)
    if switching and (shop.locked_needs or shop.failed_constraints):
        return Feedback("clarify", "needs_permission", dict(applied=shop.needs()))
    base = {} if switching else ctx.requirements
    budget = None if switching else ctx.budget
    if args.priority is not None and args.priority != base.get("priority"):
        quote = (args.priority_quote or "").strip()
        if len(quote) < 2 or quote not in shop.question:
            return Feedback(
                "clarify",
                "priority_unbound",
                dict(
                    applied=shop.needs(),
                    guidance="优先级需要本轮原话。若顾客未明确改变优先级，省略 priority 和 priority_quote 重试。",
                ),
            )
    brand = args.brand
    if brand is None and "brand" not in args.clear:
        brand = base.get("brand")
    if brand:
        brand = await shop.attributes.resolve_brand(category, brand)
        if isinstance(brand, Feedback):
            return brand
    if isinstance(args, Search) and args.diversity == "brand" and brand:
        return Feedback(
            "clarify",
            "invalid_filters",
            dict(
                applied=shop.needs(),
                guidance="只看一个品牌时用 spu 或 none。若顾客明确改为跨品牌比较，传 clear=['brand']。",
            ),
        )
    old = [] if "filters" in args.clear else base.get("filters", [])
    removing = set(args.remove_filters or [])
    if removing and (
        not removing <= {f["field"] for f in old}
        or removing.intersection(f.field for f in args.filters or [])
    ):
        return Feedback(
            "clarify",
            "invalid_filters",
            dict(applied=shop.needs(), guidance="请从当前条件中选择要撤销的属性，切换品类会自动清除旧规格。"),
        )
    filters = merge_filters(old, args)
    if filters:
        checked = await shop.attributes.validate(category, filters)
        if isinstance(checked, Feedback):
            return checked
        category = checked
    preferences = [] if "preferences" in args.clear else base.get("preferences", [])
    if args.preferences is not None:
        preferences = [p.model_dump() for p in args.preferences]
    if preferences:
        problem = await shop.attributes.validate_preferences(category, preferences)
        if problem:
            return problem
    if args.priority is not None and args.priority != "balanced":
        keys = args.priority if isinstance(args.priority, list) else [args.priority]
        adjustable = {f["field"] for f in filters if f["operator"] in ("lte", "gte")}
        if args.budget_yuan is not None or ("budget_yuan" not in args.clear and budget is not None):
            adjustable.add("budget_yuan")
        if not set(keys) <= adjustable:
            return Feedback(
                "clarify", "invalid_filters", dict(guidance="优先级只能选当前预算或有上下限的属性。")
            )
    if (shop.locked_needs or shop.failed_constraints) and filters != ctx.requirements.get("filters", []):
        return Feedback("clarify", "needs_permission", dict(applied=shop.needs()))
    shop.candidates.clear()
    shop.models.clear()
    shop.ranking = None
    shop.evidence = []
    shop.app_gap = None
    if switching:
        ctx.clear_selection_artifacts()
        shop.recent, shop.cards, shop.adjustments = [], [], []
        shop.offer_alternatives = None
        shop.action = None
    values = dict(base, budget_yuan=budget)
    if "software" in args.clear:
        values.pop("also_required", None)
    if "must" in args.clear:
        for card in ctx.cards + ctx.inspected:
            card.pop("unknown", None)
    for key in args.clear:
        values.pop(key, None)
    values.update(
        args.model_dump(
            include=set(Needs.model_fields)
            - {"clear", "reset", "priority_quote", "filters", "remove_filters"},
            exclude_none=True,
        )
    )
    values["category"] = category
    if brand:
        values["brand"] = brand
    else:
        values.pop("brand", None)
    if preferences:
        values["preferences"] = preferences
    else:
        values.pop("preferences", None)
    if filters:
        values["filters"] = filters
    else:
        values.pop("filters", None)
    if "priority" in values:
        order = priority_order(values)
        if order:
            values["priority"] = order[0] if len(order) == 1 else order
        else:
            values.pop("priority")
    ctx.budget = values.pop("budget_yuan", None)
    ctx.category = values.pop("category", None)
    ctx.requirements = values
    ctx.previews.clear()
    return {"当前选购条件": shop.needs()}
