"""按展示顺序将选购事实、待核实项与配置绑定到商品卡片。"""

from app.infrastructure import observability as obs
from app.response.comparison import advice, difference, legacy_price, within_limits
from app.response.product_facts import focus_fields, product_lines
from app.response.validator import risky
from app.shopping.pair import verify_pair


def product_facts(cards, args, context, inspecting, *, bindings=None, metadata=None):
    return render_products(cards, args, context, inspecting, bindings=bindings, metadata=metadata)[0]


def render_products(cards, args, context, inspecting, *, bindings=None, metadata=None, app_gap=None):
    """模型选择机型和比较维度，所有显示的数值均从入选配置回填。"""
    focus = focus_fields(cards, args, metadata)
    verdict = verify_pair(cards, args, metadata)
    if verdict:
        focus = list(dict.fromkeys([*verdict.fields, *focus]))
        args = args.model_copy(update={"focus": focus})
    if len(cards) == 2:
        key = args.comparison.field if args.comparison else (
            "price" if legacy_price(args.explanation) is not None else None
        )
        if key and key not in focus:
            focus = [*focus, key]
            args = args.model_copy(update={"focus": focus})
    names = [value for c in cards for value in (c["name"], c["specs"].get("os"))]
    spec = context.requirements.get("software") or {}
    if spec.get("product") and spec.get("year"):
        names.append(f"{spec['product']} {spec['year']}")
    note, fact_rows, used = product_lines(cards, args, names, metadata)
    if bindings is not None:
        bindings.extend(used)
    recommended = None
    differences = {}
    if len(cards) == 2:
        differences = {key: d for key in focus if (d := difference(cards, key, metadata)) is not None}
        if verdict:
            note, outcome, recommended = verdict.note, verdict.status, verdict.sku
        elif args.no_match:
            note, outcome = "暂未选出符合全部条件的配置。", "unverified"
        else:
            note, outcome, recommended = advice(cards, args, differences, note)
        if recommended:
            item = next(c for c in cards if c["sku"] == recommended)
            if app_gap or not within_limits(item, context, metadata):
                note = "目前无法确认这款满足全部必要条件，暂不推荐。"
                outcome, recommended = "constraints", None
        obs.event("comparison_check", outcome=outcome)
    lines = [note] if note else []
    if not cards:
        lines.append("这次没选到符合要求的配置，可以调整筛选条件。")
    elif not note and not inspecting and context.budget is not None and not args.unknown:
        lines.append(f"按 {context.budget:,} 元预算筛选，以下 {len(cards)} 款可供选择。")
    lines.extend(fact_rows)
    lines.extend(d.describe() for d in differences.values())
    if args.unknown:
        lines.append("商品目录无法核实" + "、".join(dict.fromkeys(args.unknown)) + "。")
    if cards and context.requirements.get("must"):
        must = context.requirements["must"]
        if not risky(must) and "{" not in must and "}" not in must:
            lines.append("待核实的必要条件：" + must + "。请先确认再决定是否购买。")
    return "\n".join(lines), recommended
