"""解析购买目标，重新核实配置与价格后生成预览，不直接写入购物车。"""

import re

from app.infrastructure import observability as obs
from app.memory import saved_plan
from app.runtime.loop import Feedback, Stop
from app.shopping.attributes import SchemaRequest
from app.shopping.filters import violations
from app.shopping.schemas import Purchase, Search
from app.shopping.shortlist import normalize
from app.shopping.software import (
    application_candidates,
    is_interface,
    joint_requirements,
)


def conflicting_target(shop, sku):
    """核对模型选中的序号与用户点名的商品、购买对象，不靠位置消解矛盾。"""
    ctx = shop.context
    question = normalize(shop.question)
    if ctx.recipients and re.search(
        r"(?:不要|别|不想|不用|无需|不必|取消|先不|不考虑|不需要)[^。；！？,，]{0,12}(?:预览|确认卡)|"
        r"(?:确认卡|预览).{0,8}(?:不要|取消|不用|算了)|先不考虑|先不看|只告诉我价格",
        shop.question,
    ):
        return True
    shown = dict(ctx.shown_names)
    shown.update({item["sku"]: item["name"] for item in ctx.cards + ctx.inspected})
    names = {s for s, name in shown.items() if normalize(name) and normalize(name) in question}
    if names and names != {sku}:
        return True
    if not ctx.recipients:
        return False
    positions = re.findall(r"第([一二三123])", shop.question)
    if positions:
        if len(positions) != 1:
            return True
        position = "一二三".find(positions[0]) + 1 if positions[0] in "一二三" else int(positions[0])
        if position > len(shop.recent) or shop.recent[position - 1] != sku:
            return True
    selected, excluded = set(), set()
    for fragment in re.split(r"[，。；！？,;!?]", shop.question):
        labels = {label for label in ctx.recipients if label in fragment}
        if re.search(
            r"给我自己|我自己的|我的那|我那款|我的这|我的预览|我自己那|(?:预览|确认卡|要|看)(?:一下)?我的(?:$|那|这|款)|^我的(?:先|不要|不用|别)",
            fragment,
        ):
            labels.add("本人")
        if re.search(
            r"不要|不用|别|先不|暂不|不看|不选|不预览|不考虑|不需要|算了|取消|放弃|排除", fragment
        ):
            if not labels:
                return True
            excluded.update(labels)
        else:
            selected.update(labels)
    if any(ctx.recipients.get(label, {}).get("sku") == sku for label in excluded):
        return True
    if selected and (len(selected) != 1 or ctx.recipients.get(next(iter(selected)), {}).get("sku") != sku):
        return True
    # 多个对象时模型不能擅自选择默认卡片。只排除一个人也不等于确认了另一个人。
    return not (names or selected or positions)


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

    if (
        shop.separate_tasks
        and shop.signed_in
        and not previous_preview
        and conflicting_target(shop, choices[index])
    ):
        shop.purchase_failed = True
        return Stop("clarify", "请确认要查看哪位的哪款商品预览。尚未加购。")
    ctx = shop.context
    if not ctx.recipients:
        return await verify_target(shop, choices[index], source, index, previous_preview)
    matches = [t for t in ctx.recipients.values() if t["sku"] == choices[index]]
    if len(matches) != 1:
        return Stop("clarify", "无法把这张卡唯一对应到购买对象，请先分开确认。")
    selected = matches[0]
    if selected["version"]:
        from app.tools.memory import refuses_read

        if refuses_read(shop.question) or not getattr(shop, "recipient_plan", None):
            return Stop("clarify", "请先确认是否按原选购条件复核。")
        archived = await shop.recipient_plan.load()
        if not archived or archived["version"] != selected["version"]:
            return Stop("clarify", "原选购方案已失效，请重新确认条件。")
    # 原有价格、库存、硬门槛和版本校验保持有效。不能把亲友条件提升为可保存的本人方案。
    old = (ctx.category, ctx.budget, ctx.requirements, ctx.excluded_skus)
    try:
        saved_plan.restore(ctx, selected["rules"])
        return await verify_target(shop, choices[index], source, index, previous_preview)
    finally:
        ctx.category, ctx.budget, ctx.requirements, ctx.excluded_skus = old


async def verify_target(shop, sku, source, index, previous_preview):
    result = await shop.catalog(Search(inspect_only=True, display_limit=None))
    if isinstance(result, Stop) or (isinstance(result, Feedback) and result.code == "store_unavailable"):
        return result
    obs.event("purchase_target", source="preview" if previous_preview else source, position=index + 1)
    item = shop.candidates.get(sku)
    # 内部重新核价不等于一次新推荐，不应强制模型展示其他候选卡片。
    shop.candidates.clear()
    ctx = shop.context
    shown = previous_preview or next(
        (card for card in ctx.cards + ctx.inspected if card["sku"] == sku), None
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
        return Feedback(
            "unavailable", "store_unavailable", dict(guidance="未取得最新配置版本，请稍后再核对。")
        )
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
        sku=item["sku"],
        shown_fen=round(item["yuan"] * 100),
        content_version=item.get("content_version"),
        configuration=dict(item["specs"]),
    )
    ctx.seen = list(dict.fromkeys(ctx.seen + [shop.models[item["sku"]]]))[-24:]
    ctx.category = ctx.category or item["category"]
    shop.action = "purchase"
    return Stop(
        "preview",
        shop.change_note
        + f"你选的是 {item['name']}，当前售价 ¥{item['yuan']:,.2f}。请核对配置后加入购物车。",
    )
