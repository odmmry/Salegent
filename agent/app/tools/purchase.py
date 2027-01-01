"""解析购买目标，重新核实配置与价格后生成预览，不直接写入购物车。"""

from app.infrastructure import observability as obs
from app.runtime.loop import Feedback, Stop
from app.shopping.attributes import SchemaRequest
from app.shopping.filters import violations
from app.shopping.schemas import Purchase, Search
from app.shopping.software import (
    application_candidates,
    is_interface,
    joint_requirements,
)


async def purchase(shop, args: Purchase, *, previous_preview=None):
    """序号只对应用户看到的卡片顺序。重新读目录时按 SKU 核对，禁止用其他配置替代。"""
    shop.context.previews.clear()
    if shop.failed_constraints:
        return Feedback(
            "empty" if shop.empty_snapshot is not None else "clarify",
            "needs_permission",
            dict(applied=shop.needs(), guidance="禁止自行改条件。请说明当前筛选结果并询问愿意调整哪项。"),
        )
    groups = {"recommendation": shop.recent, "inspection": [c["sku"] for c in shop.context.inspected]}
    if shop.page and shop.page.kind == "product" and shop.page.sku:
        groups["page"] = [shop.page.sku]
    groups = {kind: skus for kind, skus in groups.items() if skus}
    source = args.source
    if not source and args.position is not None and "recommendation" in groups:
        source = "recommendation"
    if not source and len({tuple(skus) for skus in groups.values()}) > 1:
        shop.purchase_failed = True
        obs.event("purchase_target", source="ambiguous")
        return Feedback(
            "clarify",
            "missing_position",
            dict(
                sources=list(groups),
                guidance="当前有不同的商品来源。请询问要买推荐中的哪款、刚核对的配置还是当前页面商品，不要猜。",
            ),
        )
    source = source or next(iter(groups), None)
    choices = groups.get(source, [])
    if not choices:
        return Feedback(
            "clarify", "no_selection", dict(sources=list(groups), guidance="找不到指定来源，请重新选择。")
        )
    if args.position is None and len(choices) != 1:
        return Feedback("clarify", "missing_position", dict(choices=len(choices)))
    index = (args.position or 1) - 1
    if index >= len(choices):
        return Feedback("clarify", "invalid_position", dict(choices=len(choices)))

    result = await shop.catalog(Search(inspect_only=True, display_limit=None))
    if isinstance(result, Stop) or (isinstance(result, Feedback) and result.code == "store_unavailable"):
        return result
    obs.event("purchase_target", source="preview" if previous_preview else source, position=index + 1)
    item = shop.candidates.get(choices[index])
    # 内部重新核价不等于一次新推荐，不应强制模型展示其他候选卡片。
    shop.candidates.clear()
    ctx = shop.context
    shown = previous_preview or next(
        (card for card in ctx.cards + ctx.inspected if card["sku"] == choices[index]), None
    )
    if item is None or item["stock"] <= 0:
        shop.purchase_failed = True
        shop.unavailable_item = shown
        shop.locked_needs = shop.needs()
        facts = dict(
            position=index + 1,
            guidance="说明原配置不能购买。可用 catalog 沿用硬条件查询替代候选，展示后请用户重新选，不能自动替换。",
        )
        if item is None:
            return Feedback("unavailable", "delisted", facts)
        return Feedback("empty", "out_of_stock", dict(facts, product=item["name"]))
    if shown and shown.get("shown_fen") is not None:
        old = shown["shown_fen"]
        if old != round(item["yuan"] * 100):
            shop.change_note = f"价格已从 ¥{old / 100:,.2f} 变为 ¥{item['yuan']:,.2f}，请确认新价格。"
    if shown and shown.get("content_version") and not item.get("content_version"):
        return Feedback("unavailable", "store_unavailable", dict(guidance="未取得最新配置版本，请稍后再核对。"))
    if shown and shown.get("content_version") and shown["content_version"] != item.get("content_version"):
        if item["category"] not in shop.attributes.schemas:
            await shop.attributes.describe(SchemaRequest(category=item["category"]))
        fields = shop.attributes.fields(item["category"])
        changes = []
        for key, old_value in shown.get("configuration", {}).items():
            new_value = item["specs"].get(key)
            if key in fields and new_value != old_value:
                field = fields[key]
                unit = "" if field.get("dataType") == "CAPACITY" else (field.get("unit") or "")
                now = f"{new_value}{unit}" if new_value is not None else "未标注"
                changes.append(f"{field['label']}从 {old_value}{unit} 变为 {now}")
        detail = "，" + "、".join(changes[:3]) if changes else ""
        shop.change_note += f"商品资料已更新{detail}，请核对当前配置。"
        obs.event("purchase_revision", changed_fields=len(changes))
    if ctx.requirements.get("filters") and shop.attributes.enabled:
        schema = await shop.attributes.validate(ctx.category, ctx.requirements["filters"])
        if isinstance(schema, Feedback):
            return schema
        checked = await shop.attributes.search(sku=item["sku"])
        if isinstance(checked, (Feedback, Stop)):
            return checked
        current = next(
            (v for g in checked["groups"] for v in g["variants"] if v["skuId"] == item["sku"]), None
        )
        if (
            not current
            or current["attributes"] != item["specs"]
            or current["totalFen"] != round(item["yuan"] * 100)
            or not current["available"]
        ):
            shop.failed_constraints = shop.needs()
            return Feedback(
                "clarify", "requirement_mismatch", dict(applied=shop.needs(), product=item["name"])
            )
    variant = {"attributes": item["specs"], "totalFen": round(item["yuan"] * 100)}
    if (
        (ctx.category and item["category"] != ctx.category)
        or (ctx.requirements.get("brand") and item.get("brand") != ctx.requirements["brand"])
        or item["sku"] in ctx.excluded_skus
        or violations(shop.needs(), variant, shop.attributes.fields(item["category"])) != {}
    ):
        shop.failed_constraints = shop.needs()
        return Feedback("clarify", "requirement_mismatch", dict(applied=shop.needs(), product=item["name"]))
    spec = ctx.requirements.get("software")
    extra = ctx.requirements.get("also_required") or []
    if extra:
        accepted, shop.evidence, shop.app_gap, shop.checks = joint_requirements(
            ([spec] if spec else []) + extra, {item["sku"]: item}
        )
        if not accepted:
            shop.failed_constraints = shop.needs()
            return Feedback(
                "clarify", "software_no_match", dict(applied=shop.needs(), constraints=shop.checks)
            )
    elif spec and not is_interface(spec):
        accepted, shop.evidence, shop.app_gap = application_candidates(spec, {item["sku"]: item})
        if not accepted:
            shop.failed_constraints = shop.needs()
            return Feedback("clarify", "software_no_match", dict(applied=shop.needs()))
    elif spec:
        platform = str(item["specs"].get("os") or "").partition(" ")[0]
        if shop.software_verdicts(spec, {platform})[platform] != "INTERFACE_SUPPORTED":
            shop.failed_constraints = shop.needs()
            status = shop.evidence[0]["status"]
            return Feedback(
                "clarify",
                "software_conflict" if status == "BLOCKED" else "interface_unverified",
                dict(status=status),
            )
    shop.cards = [item]
    ctx.preview_name = item["name"]
    ctx.previews = [item["sku"]]
    # 用上一次实际展示的预览比较变化，不改写原推荐名次或最近查看项。
    ctx.preview_snapshot = dict(
        sku=item["sku"], shown_fen=round(item["yuan"] * 100),
        content_version=item.get("content_version"), configuration=dict(item["specs"])
    )
    ctx.seen = list(dict.fromkeys(ctx.seen + [shop.models[item["sku"]]]))[-24:]
    ctx.category = ctx.category or item["category"]
    shop.action = "purchase"
    return Stop(
        "preview",
        shop.change_note
        + f"你选的是 {item['name']}，当前售价 ¥{item['yuan']:,.2f}。请核对配置后加入购物车。",
    )
