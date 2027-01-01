"""两张卡片只比较同口径的已知数值。推荐绑定 SKU，不信任模型自行计算的方向和差额。"""
from dataclasses import dataclass
from decimal import Decimal
import re

from app.response.product_facts import measurement_note
from app.shopping.filters import violations
from app.shopping.values import NUMERIC, numeric


def _number(value):
    return format(value.normalize(), "f")


@dataclass(frozen=True)
class Difference:
    field: str
    label: str
    unit: str
    delta: Decimal  # 第一款减第二款，已统一单位

    def better(self, direction):
        if not self.delta:
            return None
        return 0 if (self.delta > 0) == (direction == "max") else 1

    def describe(self):
        if not self.delta:
            return f"两款{self.label}相同。"
        which = "第一款" if self.delta > 0 else "第二款"
        word = {"price": "贵", "weight_g": "重"}.get(self.field)
        if not word:
            more = {"个月": "长", "天": "长", "英寸": "大", "Hz": "高", "nit": "高"}.get(self.unit, "多")
            word = f"的{self.label}{more}"
        return f"{which}{word} {_number(abs(self.delta))}{self.unit}。"

    def priority(self, low):
        if self.field == "price":
            return "省钱" if low else "较高的价格"
        if self.field == "weight_g":
            return "轻便" if low else "较重的机身"
        adjectives = {"GB": ("小", "大"), "英寸": ("小", "大"), "个月": ("短", "长"),
                      "天": ("短", "长"), "个": ("少", "多")}
        adj = adjectives.get(self.unit, ("低", "高"))[0 if low else 1]
        return f"更{adj}的{self.label}"


def difference(cards, key, metadata):
    if len(cards) != 2 or cards[0]["category"] != cards[1]["category"]:
        return None
    if key == "price":
        a, b = (Decimal(str(c["yuan"])) for c in cards)
        return Difference(key, "价格", "元", a - b)
    fields = (metadata or {}).get(cards[0]["category"], {}).get("fields", [])
    field = next((f for f in fields if f["key"] == key), None)
    if not field or field["dataType"] not in NUMERIC:
        return None
    kind = field["dataType"]
    values = [numeric(c["specs"].get(key), kind) for c in cards]
    if None in values:
        return None
    unit = "GB" if kind == "CAPACITY" else field.get("unit") or ""
    # 例如裸机重量和含电源重量。无法验证口径一致时，保留各自原值，禁止相减。
    notes = [measurement_note(c["specs"], key, field.get("unit") or "") for c in cards]
    if notes[0] != notes[1] or len(notes[0]) > 80:
        return None
    return Difference(key, field["label"], unit, Decimal(str(values[0])) - Decimal(str(values[1])))


# 兼容旧工具的单句低价建议。只提取意向，不能把未校验的原句拼回卡片。
_PRICE = re.compile(r"(?:如果(?:优先考虑价格|更想省钱)，|第([一二])款更便宜，)建议选第([一二])款[。！]?")


def legacy_price(text):
    match = _PRICE.fullmatch((text or "").strip())
    if match and (not match[1] or match[1] == match[2]):
        return "一二".index(match[2])
    return None


def advice(cards, selection, differences, note):
    """返回页面文案、判定原因和最终支持的 SKU。证据不成立时不替顾客更换推荐对象。"""
    choice = selection.comparison
    if choice:
        field, direction, sku = choice.field, choice.direction, choice.sku
    else:
        pos = legacy_price(selection.explanation)
        if pos is None:
            # 两款的旧式自由文案不作比较依据。保留不含比较结论的既有提示。
            if re.fullmatch(r"(?:请|建议)先(?:核对|确认|看)(?:系统|软件版本|常用软件的要求|使用场景)。?", note):
                return note, "neutral", None
            return "", "unstructured" if note else "none", None
        field, direction, sku = "price", "min", cards[pos]["sku"]
    if selection.unknown:
        return "", "unknown", None
    if sku not in {c["sku"] for c in cards}:
        return "", "unbound", None
    diff = differences.get(field)
    if diff is None:
        return "缺少同口径的数据，暂时无法按这项条件选出更合适的一款。", "missing", None
    winner = diff.better(direction)
    if winner is None:
        return "", "tie", None
    if cards[winner]["sku"] != sku:
        return "推荐理由与当前配置不符，暂不据此推荐。请核对以下差异。", "conflict", None
    which = ("第一款", "第二款")[winner]
    priority = diff.priority(direction == "min")
    return f"如果优先考虑{priority}，建议选{which}。", "verified", sku


def within_limits(item, context, metadata):
    """复核已有卡片时可以查看超出新门槛的商品，但不可再把它当作合格推荐。"""
    needs = dict(context.requirements, budget_yuan=context.budget)
    if context.category and context.category != item["category"]:
        return False
    if needs.get("brand") and needs["brand"] != item.get("brand"):
        return False
    if needs.get("must") or item["sku"] in context.excluded_skus or item["stock"] <= 0:
        return False
    fields = (metadata or {}).get(item["category"], {}).get("fields", [])
    available = {f["key"]: f for f in fields if "operators" in f}
    variant = dict(totalFen=round(item["yuan"] * 100), attributes=item["specs"])
    return violations(needs, variant, available) == {}
