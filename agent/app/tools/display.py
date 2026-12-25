"""按候选范围检查模型选品、分组和展示字段，记录实际展示顺序。"""

from app.infrastructure import observability as obs
from app.response.cards import product_facts
from app.response.product_facts import FIELDS
from app.runtime.loop import Feedback, Stop
from app.shopping.attributes import SchemaRequest
from app.shopping.schemas import Selection
from app.shopping.shortlist import group_key


def remember_cards(shop, gaps):
    """保留推荐槽位和最近核价两个独立顺序。价格只用于展示差额，未核实项按 SKU 继承。"""
    ctx = shop.context
    ctx.previews.clear()
    previous = {c["sku"]: c for c in ctx.cards + ctx.inspected}
    shown = []
    for item in shop.cards:
        prior = previous.get(item["sku"], {})
        shown.append(
            dict(
                sku=item["sku"],
                name=item["name"],
                brand=item.get("brand"),
                category=item["category"],
                configuration={
                    k: item["specs"][k] for k in list(item["specs"])[:12] if item["specs"].get(k) is not None
                },
                shown_fen=round(item["yuan"] * 100),
                unknown=list(dict.fromkeys(prior.get("unknown", []) + gaps)),
            )
        )
    if shop.search.inspect_only:
        ctx.inspected = shown
        for card in ctx.cards:
            updated = next((s for s in shown if s["sku"] == card["sku"]), None)
            if updated:
                card.update(updated)
    else:
        ctx.inspected.clear()
        ctx.cards = shown
        ctx.recent = [card["sku"] for card in shown]
    ctx.seen = list(dict.fromkeys(ctx.seen + [shop.models[c["sku"]] for c in shown]))[-24:]


def display_group(shop, sku):
    return group_key(shop.search.policy, sku, shop.models[sku], shop.candidates[sku])


def display_groups(shop):
    groups = {}
    for sku in shop.candidates:
        key = display_group(shop, sku)
        if key is not None:
            groups.setdefault(key, []).append(sku)
    return groups


def focus_options(shop, products):
    options = set(FIELDS)
    for item in products:
        options.update(shop.attributes.fields(item["category"]).keys() & item["specs"].keys())
    return sorted(options)


def selection_issue(shop, cause, **facts):
    """只记录错误类别，向模型回传可执行的纠正范围，不记录顾客原话。"""
    obs.event("selection_rejected", cause=cause, diversity=shop.search.policy)
    return Feedback("clarify", "invalid_selection", dict(cause=cause, **facts))


async def select(shop, args: Selection):
    if not shop.candidates or any(s not in shop.candidates for s in args.skus):
        return selection_issue(shop, "sku", available=list(shop.candidates))
    # 保留完整检索结果供模型比较。只将实际展示的配置写入后续指代和换款历史。
    limit = shop.search.limit
    proposed = list(dict.fromkeys(args.skus))
    ordered = proposed
    if shop.search.policy != "none":
        first = {}
        for sku in ordered:
            key = display_group(shop, sku)
            if key is not None:
                first.setdefault(key, sku)
        ordered = list(first.values())
        groups = shop.display_groups()
        available = len(groups)
        if len(ordered) < min(limit, available, len(proposed)):
            return selection_issue(
                shop,
                "group",
                diversity=shop.search.policy,
                choose_one_per_group=list(groups.values()),
                limit=limit,
                guidance="请从不同组各选一个 SKU，不要重复查询。",
            )
        # 默认推荐允许组数不足时用已有配置补位。显式要求不同型号或品牌时不凑数。
        if shop.search.diversity is None and available < limit:
            ordered.extend(k for k in proposed if k not in ordered)
    if ordered[:limit] != proposed[:limit]:
        # 移除或调整了配置时，原说明里的序号可能已经指向另一张卡片。
        args = args.model_copy(update={"explanation": None})
    selected = [shop.candidates[s] for s in ordered[:limit]]
    for category in {c["category"] for c in selected}:
        if category not in shop.attributes.schemas:
            await shop.attributes.describe(SchemaRequest(category=category))
    allowed = shop.focus_options(selected)
    if any(key not in allowed for key in args.focus):
        return selection_issue(
            shop,
            "focus",
            focus_options=allowed,
            guidance="沿用已选 SKU，focus 仅用 focus_options 内的字段或省略。不可猜测缺失参数。",
        )
    shop.cards = selected
    if shop.cards and not shop.search.inspect_only and shop.context.requirements.get("filters"):
        keys = [f["field"] for f in shop.context.requirements["filters"]]
        args = args.model_copy(update={"focus": list(dict.fromkeys(["price", *keys, *args.focus]))[:5]})
    obs.event(
        "display_selected",
        proposed=len(args.skus),
        display_limit=limit,
        diversity=shop.search.policy,
        shown=len(shop.cards),
    )
    if not shop.cards:
        shop.candidates.clear()
        return Feedback("clarify", "no_selection", dict(applied=shop.needs(), unknown=args.unknown))
    gaps = list(dict.fromkeys(args.unknown))
    if shop.app_gap and "软件兼容性" not in gaps:
        gaps.append("软件兼容性")
    ctx = shop.context
    categories = {card["category"] for card in shop.cards}
    # 展示时已提醒的证据缺口必须和卡片一起保留，避免加购时仅靠模型重新提取。
    # 保存展示时的价格仅供下次比对，不能用于结算。
    baseline = shop.unavailable_item or (
        ctx.cards[0] if shop.search.alternatives and len(ctx.cards) == 1 else None
    )
    remember_cards(shop, gaps)
    if not shop.search.inspect_only and len(categories) == 1:
        ctx.category = next(iter(categories))
    if shop.app_gap:
        args = args.model_copy(
            update={"unknown": [u for u in args.unknown if u not in ("软件兼容性", "其他要求")]}
        )
    text = product_facts(
        shop.cards,
        args,
        shop.context,
        shop.search.inspect_only,
        bindings=shop.bindings,
        metadata=shop.attributes.schemas,
    )
    if shop.app_gap:
        text += f"\n仍需核实{shop.app_gap}。"
    if baseline and baseline.get("shown_fen") and not shop.search.inspect_only:
        delta = round(shop.cards[0]["yuan"] * 100) - baseline["shown_fen"]
        difference = "相同" if delta == 0 else ("高" if delta > 0 else "低") + f" ¥{abs(delta) / 100:,.2f}"
        text += f"\n当前首选价格与上次展示的 {baseline['name']} 相比{difference}。"
        if shop.unavailable_item:
            text += "原配置已不可购买，未自动替换或加购。"
    return Stop("answered", text)
