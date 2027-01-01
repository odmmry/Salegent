"""本轮事实引用。只解析已登记的展示字段，不执行模板表达式，也不通过属性路径读取业务对象。"""
from dataclasses import dataclass
import re

from app.infrastructure import observability as obs
from app.response.validator import rationale

FIELDS = {"brand": ("品牌", ""), "price": ("价格", "元"), "stock": ("库存", "件")}


def focus_fields(cards, selection, metadata):
    if selection.focus:
        return list(dict.fromkeys(selection.focus))
    fields = [f["key"] for c in cards for f in (metadata or {}).get(c.get("category"),{}).get("fields",[])
              if f["key"] in c["specs"]]
    return ["price", *list(dict.fromkeys(fields))[:3]]


TOKEN = re.compile(r"\{\{(product_[1-3])\.([a-z][a-z0-9_]*)\}\}")


@dataclass(frozen=True)
class Fact:
    ref: str
    sku: str
    field: str
    display: str


def measurement_note(values, key, unit):
    base = key.removesuffix("_" + unit.lower()) if unit else key
    note = values.get(f"{key}_note") or values.get(f"{base}_note")
    return note.strip() if isinstance(note, str) else ""


def product_table(cards, metadata=None):
    """排序、去重和截断之后才分配编号。值与卡片读自同一份 Java 快照。"""
    table = {}
    for index, card in enumerate(cards, 1):
        values = dict(card["specs"], brand=card.get("brand"), price=card["yuan"], stock=card["stock"])
        fields = dict(FIELDS)
        for field in (metadata or {}).get(card.get("category"),{}).get("fields", []):
            fields.setdefault(field["key"],(field["label"],"" if field["dataType"]=="CAPACITY" else field["unit"]))
            if field["dataType"] == "BOOLEAN" and field["key"] in values:
                values[field["key"]] = {"true":"支持","false":"不支持"}.get(str(values[field["key"]]).lower())
        for key, (label, unit) in fields.items():
            ref = f"product_{index}.{key}"
            value = values.get(key)
            display = f"{label}未提供"
            if value is not None:
                number = f"{value:,.2f}" if key == "price" else str(value)
                display = f"{label} {number}{unit}"
                # 目录可用字段名或去除单位后缀的字段名附注，例如 weight_g 与 weight_note。
                note = measurement_note(values, key, unit)
                if key not in FIELDS and 0 < len(note) <= 80:
                    display += f"（{note}）"
            table[ref] = Fact(ref, card["sku"], key, display)
    return table


def product_lines(cards, selection, names, metadata=None):
    """建议可以自由措辞。含引用的句子按卡片重新分组，名称、字段标签和单位一起回填，防止错配。"""
    table = product_table(cards, metadata)
    fields = focus_fields(cards, selection, metadata)
    requested = []
    prose = []
    invalid = False
    for part in re.split(r"(?<=[。！？\n])", selection.explanation or ""):
        if not ("{" in part or "}" in part):
            prose.append(part)
            continue
        rest = TOKEN.sub("", part)
        refs = [f"{scope}.{field}" for scope, field in TOKEN.findall(part)]
        if "{" in rest or "}" in rest or any(ref not in table for ref in refs):
            invalid = True
        else:
            requested.extend(refs)

    note = rationale("".join(prose), names)
    if invalid:
        # 引用有误时整段退回卡片字段，避免留下指代另一台机器的建议。
        note = ""
        requested.clear()
    rows, used = [], []
    for index, card in enumerate(cards, 1):
        scope = f"product_{index}."
        refs = [ref for ref in requested if ref.startswith(scope)]
        refs.extend(scope + key for key in fields if selection.focus or key in ("price", "stock")
                    or card["specs"].get(key) is not None)
        facts = [table[ref] for ref in dict.fromkeys(refs) if ref in table]
        used.extend(facts)
        rows.append(card["name"] + "，" + "，".join(f.display for f in facts) + "。")
    obs.event("facts_resolved", outcome="fallback" if invalid else "bound",
              references=len(used), requested=len(requested), products=len(cards))
    return note, rows, used
