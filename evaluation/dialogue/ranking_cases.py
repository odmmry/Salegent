"""独立的自然语言排序审计，用当前商城全量快照打分，不复用 Agent 的排名实现。"""
from decimal import Decimal, InvalidOperation
import re
import unicodedata


RANKING = {
    "rank_desktop": [
        ("一万元以内的台式机，挑三个不同品牌，按内存从大到小，同内存选便宜的。",
         dict(count=3, category="desktop", budget=10000, group="brand", order=["-ram_gb", "price"])),
        ("买第三款，帮我确认下配置。", dict(count=1, category="desktop", budget=10000, position=3, order=[])),
    ],
    "rank_laptop": [
        ("预算8000元，笔记本内存至少16GB。选最轻的三个型号，同样重的话便宜的排前面。",
         dict(count=3, budget=8000, ram=16, group="spu", order=["weight_g", "price"])),
        ("预算和内存不变，不看重量了，直接给我最便宜的两个型号。",
         dict(count=2, budget=8000, ram=16, group="spu", order=["price"])),
    ],
    "rank_watch": [
        ("智能手表预算2000元，按典型续航天数降序给我前两款不同型号，续航相同按价格升序。",
         dict(count=2, category="smart_watch", budget=2000, group="spu", order=["-typical_days", "price"])),
    ],
    "rank_soft": [
        ("8000元内，通勤用，笔记本稍微轻一点就行，综合考虑推荐两种型号。",
         dict(count=2, budget=8000, order=[], soft_preference=["weight_g", "min"])),
    ],
    "rank_negative": [
        ("8000元内找两款不同型号的笔记本，不用按价格排序，我想看看各自有什么特点。",
         dict(count=2, budget=8000, order=[], excluded_sort_labels=["价格", "价钱", "售价", "到手价", "含运费价"])),
    ],
}


def _number(value):
    """只比较同一字段、单位已统一的目录数值。未知值不能推断为零。"""
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def preference_signal(cards, eligible, preference):
    """只判可单独替换的劣选，不强迫偏好成为排序，也不把无对照算作偏好命中。"""
    field, direction = preference
    if direction not in ("min", "max"):
        raise ValueError("偏好方向应为 min 或 max")
    chosen = {c["sku"] for c in cards}
    models = {eligible[k]["model"] for k in chosen if k in eligible}
    supported = set()
    for sku in chosen.intersection(eligible):
        item = eligible[sku]
        specs = {k: v for k, v in item["specs"].items() if k != field}
        value = _number(item["fen"] if field == "price" else item["specs"].get(field))
        if value is None:
            continue
        occupied = models - {item["model"]}
        for other_sku, other in eligible.items():
            if other_sku in chosen or other["model"] in occupied:
                continue  # 替换后仍须提供不同型号
            if field != "price" and item["fen"] != other["fen"]:
                continue
            if specs != {k: v for k, v in other["specs"].items() if k != field}:
                continue
            alt = _number(other["fen"] if field == "price" else other["specs"].get(field))
            if alt is None or alt == value:
                continue
            if (alt < value) == (direction == "min"):
                return "dominated"
            supported.add(sku)
    return "supported" if chosen and supported == chosen else "inconclusive"


def claims_excluded_sort(answer, labels):
    """离线审计只识别明确宣称的排序。价格展示、偶然同序及否定/假设句不据此判错。"""
    text = re.sub(r"[^\S\n]+", "", unicodedata.normalize("NFKC", answer))
    field = "(?:" + "|".join(map(re.escape, labels)) + ")"
    claim = (
        r"(?:我(?:们)?|本次|这次|以下(?:推荐)?|这两款|结果|推荐结果)?"
        r"(?:将|会|仍然|仍|已(?:经)?|继续|选择|默认|决定|严格|强制|只|仅)*"
        r"(?:按(?:照)?|依照|根据|以)" + field +
        r"(?:为(?:唯一)?(?:标准|依据)|来|进行|强制|严格|优先|重新)*"
        r"(?:排(?:序|列|名)|升序|降序|从(?:低到高|高到低)|由(?:低到高|高到低))"
        r"(?!的话|[是并]?不|未|会|吗|是否|并非|并未|可能)"
    )
    return any(re.match(claim, clause) for clause in re.split(r"[。!,:;\n]", text) if not clause.endswith("?"))


def judge_ranking(data, expected, eligible, *, require_receipt=True, diagnostics=None):
    receipt = data.get("ranking")
    issues = []
    if not expected["order"]:
        if receipt:
            issues.append("普通推荐或购买预览误带强制排名")
        if pref := expected.get("soft_preference"):
            signal = preference_signal(data["products"], eligible, pref)
            if diagnostics is not None:
                diagnostics["soft_preference"] = signal
            if signal == "dominated":
                issues.append("相同条件下存在更符合偏好的可替代配置")
        if labels := expected.get("excluded_sort_labels"):
            if claims_excluded_sort(data["answer"], labels):
                issues.append("答复明确宣称按用户排除的条件排序")
        return issues
    if not receipt and require_receipt:
        return ["明确排序请求缺少排名依据"]
    order = [(s.lstrip("-"), "max" if s.startswith("-") else "min") for s in expected["order"]]
    group = expected["group"]
    if receipt:
        actual = [(k["field"], k["direction"]) for k in receipt["by"]]
        if [k for k, _ in actual] != [k for k, _ in order]:
            issues.append("排序字段缺失、多余或优先级错误")
        elif actual != order:
            issues.append("排序方向错误")
        if receipt["diversity"] != group:
            issues.append("分组策略错误")
        if receipt["requested"] != expected["count"]:
            issues.append("请求数量错误")
    rows = []
    for sku, item in eligible.items():
        key = item["model"]
        if group == "brand":
            key = " ".join(unicodedata.normalize("NFKC", item["brand"] or "").casefold().split())
        values = [item["fen"] if name == "price" else item["specs"].get(name) for name, _ in order]
        if not key or any(v in ("", None) for v in values):
            continue
        score = tuple(Decimal(str(v)) * (1 if d == "min" else -1) for v, (_, d) in zip(values, order))
        rows.append((score, sku, key))
    if receipt and (receipt["matched"] != len(eligible) or receipt["comparable"] != len(rows)):
        issues.append("排序披露的筛选或比较范围与商城不符")
    selected = {}
    for _, sku, key in sorted(rows):
        selected.setdefault(key, sku)
    if [c["sku"] for c in data["products"]] != list(selected.values())[:expected["count"]]:
        issues.append("展示配置或先后顺序与全量排名不一致")
    return issues
