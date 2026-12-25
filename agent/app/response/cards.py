"""按展示顺序将选购事实、待核实项与配置绑定到商品卡片。"""

from decimal import Decimal

from app.response.product_facts import focus_fields, product_lines
from app.response.validator import risky
from app.shopping.values import numeric


def product_facts(cards, args, context, inspecting, *, bindings=None, metadata=None):
    """模型选择机型和比较维度，所有显示的数值均从入选配置回填。"""
    focus = focus_fields(cards, args, metadata)
    names = [value for c in cards for value in (c["name"], c["specs"].get("os"))]
    spec = context.requirements.get("software") or {}
    if spec.get("product") and spec.get("year"):
        names.append(f"{spec['product']} {spec['year']}")
    note, fact_rows, used = product_lines(cards, args, names, metadata)
    if bindings is not None:
        bindings.extend(used)
    lines = [note] if note else []
    if not cards:
        lines.append("这次没选到符合要求的配置，可以调整筛选条件。")
    elif not note and not inspecting and context.budget is not None:
        lines.append(f"按 {context.budget:,} 元预算筛选，以下 {len(cards)} 款可供选择。")
    lines.extend(fact_rows)
    rows = [dict(c["specs"], price=c["yuan"]) for c in cards]
    if len(rows) == 2:
        for key in focus:
            definitions = [
                next(
                    (
                        f
                        for f in (metadata or {}).get(c.get("category"), {}).get("fields", [])
                        if f["key"] == key
                    ),
                    None,
                )
                for c in cards
            ]
            if key == "price":
                label, unit = "贵", "元"
                values = [row[key] for row in rows]
            elif (
                definitions[0]
                and definitions[0] == definitions[1]
                and definitions[0]["dataType"] in ("INTEGER", "NUMBER", "CAPACITY")
            ):
                f = definitions[0]
                label, unit = "的" + f["label"] + "高", f["unit"]
                values = [numeric(row.get(key), f["dataType"]) for row in rows]
            else:
                continue
            if None not in values:
                diff = Decimal(str(values[0])) - Decimal(str(values[1]))
                if diff:
                    which = "第一款" if diff > 0 else "第二款"
                    lines.append(f"{which}{label} {abs(diff):f}{unit}。")
    if args.unknown:
        lines.append("商品目录无法核实" + "、".join(dict.fromkeys(args.unknown)) + "。")
    if cards and context.requirements.get("must"):
        must = context.requirements["must"]
        if not risky(must) and "{" not in must and "}" not in must:
            lines.append("待核实的必要条件：" + must + "。请先确认再决定是否购买。")
    return "\n".join(lines)
