"""仅在两款展示卡内验证显式数值取舍。不会替模型另选商品或创建交易。"""

from dataclasses import dataclass
from decimal import Decimal
import operator

from app.response.comparison import difference, _number
from app.shopping.values import numeric


PAIR_GUIDE = """先填 plan，再作决定。依次检查以下内容。
1. 数值硬条件放 limits。每个 limit 分别填写 matched（仅本条合格的 SKU），各项交集写入 eligible_skus。两款各自违反不同门槛也是空集。不要取并集。空集合必须填 no_match=true，不可推荐。只剩一台就选它，用硬门槛作为依据。
2. 填写用户在合格商品中依次比较的 priorities，前一项打平才考虑下一项。无偏好则留空。
3. 愿为某优势多付的钱是差价上限 extra_yuan。用 price_gap_yuan 逐项比较，premium_ok 表示是否过线。相等时严格小于为 false、含上限为 true。若为 false 必须回到低价款，comparison 用 price min。
4. 写入模型自己的决定，先核对 skus 是否保持输入顺序。目录不能证明实测表现，缺依据时仅给一个 unknown，不填 plan 或 comparison。"""


OPS = {
    "lt": (operator.lt, "小于"),
    "lte": (operator.le, "不超过"),
    "gt": (operator.gt, "大于"),
    "gte": (operator.ge, "至少"),
    "eq": (operator.eq, "等于"),
}


@dataclass(frozen=True)
class Verdict:
    status: str
    note: str
    fields: tuple[str, ...] = ()
    sku: str | None = None


def passes(value, cutoff):
    return OPS[cutoff.op][0](value, Decimal(str(cutoff.value)))


def threshold(cutoff, unit):
    return f"{OPS[cutoff.op][1]}{_number(Decimal(str(cutoff.value)))}{unit}"


def verify_pair(cards, selection, metadata):
    """核验模型提出的规则和对象。规则不能证明模型理解了用户的全部意图。"""
    plan = selection.plan
    if not plan or len(cards) != 2:
        return None
    if selection.unknown:
        return Verdict("unknown", "")
    keys = [rule.field for rule in (*plan.limits, *plan.priorities)]
    extra = plan.extra_yuan
    if extra:
        keys.append("price")
    fields = tuple(dict.fromkeys(keys))
    diffs = {key: difference(cards, key, metadata) for key in fields}
    if not fields or any(diffs[r.field] is None for r in plan.limits):
        return Verdict("missing", "缺少同口径的参数，暂时无法按这些条件选择。", fields)
    if extra and (extra.op not in ("lt", "lte") or not plan.priorities):
        return Verdict("invalid", "需要先确认愿意为哪项优势多付多少钱。", fields)
    types = {
        f["key"]: f["dataType"] for f in (metadata or {}).get(cards[0]["category"], {}).get("fields", [])
    }
    eligible = [True, True]
    limits = []
    deciding = set()
    for rule in plan.limits:
        diff = diffs[rule.field]
        matched = []
        for i, card in enumerate(cards):
            value = (
                card["yuan"]
                if rule.field == "price"
                else numeric(card["specs"][rule.field], types[rule.field])
            )
            ok = passes(Decimal(str(value)), rule)
            eligible[i] &= ok
            if ok:
                matched.append(card["sku"])
        if rule.matched is not None and sorted(matched) != sorted(rule.matched):
            return Verdict("conflict", f"请重新核对{diff.label}是否达标。", fields)
        if len(matched) == 1:
            deciding.add(
                (
                    rule.field,
                    "min" if diff.better("min") == (0 if cards[0]["sku"] in matched else 1) else "max",
                )
            )
        limits.append(diff.label + threshold(rule, diff.unit))
    joint = "、".join(limits)
    actual = [card["sku"] for card, keep in zip(cards, eligible) if keep]
    if plan.eligible_skus is not None and sorted(plan.eligible_skus) != sorted(actual):
        return Verdict("conflict", "合格清单与已核实的门槛不符，请重新核对。", fields)
    if (
        extra
        and all(eligible)
        and diffs["price"] is not None
        and plan.premium_ok is not None
        and plan.premium_ok != passes(abs(diffs["price"].delta), extra)
    ):
        return Verdict("conflict", "差价是否达标的判断与标价不符，请重新核对。", fields)
    if not any(eligible):
        if selection.comparison or not selection.no_match:
            return Verdict("conflict", "请重新核对是否存在满足全部条件的商品。", fields)
        return Verdict("none", f"两款都不满足全部硬性条件（{joint}）。", fields)
    reason = ""
    if sum(eligible) == 1:
        best = eligible.index(True)
        reason = f"只有第{'一二'[best]}款符合{joint}的要求"
    else:
        if limits:
            reason = f"两款都符合{joint}的要求。"
        deciding.clear()
        for preference in plan.priorities:
            diff = diffs[preference.field]
            if diff is None:
                return Verdict("missing", "缺少同口径的参数，暂时无法按这些条件选择。", fields)
            best = diff.better(preference.direction)
            if best is not None:
                deciding.add((preference.field, preference.direction))
                reason += "优先考虑" + diff.priority(preference.direction == "min")
                break
        else:
            return Verdict("tie", "按现有条件无法分出首选。", fields)
        if extra:
            cost = diffs["price"]
            if cost is None:
                return Verdict("missing", "缺少同口径的价格，暂时无法验证差价。", fields)
            cheaper = cost.better("min")
            if cheaper is not None and cheaper != best:
                amount = abs(cost.delta)
                accepted = passes(amount, extra)
                relation = "符合" if accepted else "不符合"
                reason += f"，差价 {_number(amount)}元，{relation}“{threshold(extra, '元')}”的要求"
                if not accepted:
                    best = cheaper
                    deciding = {("price", "min")}
                    reason += "，按备选条件选低价款"
    sku = cards[best]["sku"]
    if selection.no_match or not selection.comparison or selection.comparison.sku != sku:
        return Verdict("conflict", "选中的配置与给定条件矛盾，暂不推荐。", fields)
    if (selection.comparison.field, selection.comparison.direction) not in deciding:
        return Verdict("conflict", "请核对决定选择的字段和比较方向。", fields)
    return Verdict("verified", f"{reason}，建议选第{'一二'[best]}款。", fields, sku)


def pair_facts(cards):
    """与偏好无关的可观测事实。不读用户原话，不求解或输出推荐对象。"""
    if len(cards) != 2:
        return {}
    gap = abs(Decimal(str(cards[0]["yuan"])) - Decimal(str(cards[1]["yuan"])))
    return {"price_gap_yuan": float(gap)}


def rule_key(args):
    """修正资格或差价计算时固定原序、硬条件和偏好，防止把修改题意当作改对。"""
    plan = args.plan
    if plan is None:
        return None
    return (
        tuple(args.skus),
        tuple(sorted((c.field, c.op, c.value) for c in plan.limits)),
        tuple((p.field, p.direction) for p in plan.priorities),
        (plan.extra_yuan.op, plan.extra_yuan.value) if plan.extra_yuan else None,
    )


def price_checks(cards, plan):
    """仅在模型提交的价格合格清单冲突时，反馈当前数值关系。不给推荐对象。"""
    rows = []
    for rule in plan.limits:
        if rule.field != "price" or rule.matched is None:
            continue
        prices = {c["sku"]: Decimal(str(c["yuan"])) for c in cards}
        if sorted(s for s, p in prices.items() if passes(p, rule)) == sorted(rule.matched):
            continue
        bound = Decimal(str(rule.value))
        for sku, p in prices.items():
            relation = "<" if p < bound else ">" if p > bound else "="
            rows.append(dict(sku=sku, condition=rule.op, yuan=f"{p} {relation} {bound}"))
    return {"price_checks": rows} if rows else {}
