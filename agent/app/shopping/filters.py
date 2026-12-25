"""商品硬条件统一判定。每套调整方案都来自一条可售配置，优先改变最少的条件。"""
from copy import deepcopy
import operator
from secrets import token_urlsafe
from time import time

from app.shopping.values import numeric
from app.shopping.software import joint_requirements


def bounds(needs):
    """同一属性的上下界分别记录，顾客放宽一端时不影响另一端。"""
    limits = {}
    if needs.get("budget_yuan") is not None:
        limits["budget_yuan"] = needs["budget_yuan"]
    for c in needs.get("filters", []):
        if c["operator"] in ("gte","lte"):
            limits[bound_key(needs, c)] = c["value"]
    return limits


def bound_key(needs, c):
    key = c["field"]
    if sum(f["field"] == key for f in needs["filters"]) > 1:
        return key + ":" + c["operator"]
    return key


def rules(needs, schema):
    fields = {f["key"]:f for f in schema.get("fields", [])}
    result = {"budget_yuan": ("预算上限","元","lte")}
    for c in needs.get("filters",[]):
        if c["operator"] in ("gte","lte"):
            field = fields.get(c["field"], {})
            label = field.get("label", c["field"])
            label = label+"上限" if c["operator"]=="lte" else "最低"+label
            result[bound_key(needs,c)] = (label, field.get("unit",""), c["operator"])
    return result


_COMPARISONS = {"gte":operator.ge,"lte":operator.le,"lt":operator.lt,"gt":operator.gt,"eq":operator.eq}


def violations(needs, variant, fields):
    """仅非严格数值上下界参与试算。缺失、排除、等值和严格条件不允许放宽。"""
    changes = {}
    budget = needs.get("budget_yuan")
    if budget is not None and variant["totalFen"] > budget*100:
        changes["budget_yuan"] = (variant["totalFen"]+99)//100
    for c in needs.get("filters", []):
        key, op, target = c["field"], c["operator"], c["value"]
        raw = variant["attributes"].get(key)
        f = fields.get(key)
        if not f or op not in f["operators"] or raw is None or not str(raw).strip():
            return None
        kind = f["dataType"]
        if kind in ("INTEGER","NUMBER","CAPACITY"):
            value = numeric(raw,kind)
            if value is None:
                return None
            if not _COMPARISONS[op](value,target):
                if op not in ("gte","lte"):
                    return None
                changes[bound_key(needs,c)] = value
        elif kind == "BOOLEAN":
            if str(raw).lower() != str(target).lower():
                return None
        elif op in ("starts_with","not_starts_with"):
            if str(raw).lower().startswith(target.lower()) != (op=="starts_with"):
                return None
        elif op == "in":
            if raw not in target:
                return None
        elif op == "contains":
            if target not in str(raw):
                return None
        elif raw != target:
            return None
    return changes


MAX_CHOICES = 4


def priority_order(needs):
    """兼容单项存档。只比较仍有数值门槛的条件，零预算也是有效门槛。"""
    raw = needs.get("priority", [])
    keys = [raw] if isinstance(raw, str) else raw or []
    available = {k.split(":")[0] for k in bounds(needs)}
    return [key for key in keys if key in available]


def representatives(needs, deltas):
    """逐项筛选最小让步，保留每一级的代表方案，最后才限制展示数量。"""
    keys = priority_order(needs)
    needs = bounds(needs)
    baseline = _minimum_changes(needs, deltas)

    def distance(delta, key):
        return sum(abs(value-needs[k]) for k,value in delta.items() if k.split(":")[0]==key)

    if not baseline or not keys:
        return baseline

    # 同一维度内比较，前一项有差距时，后面的优势不能抵消。相同时才轮到下一项。
    groups = [baseline]
    remaining = deltas
    for key in keys:
        best = min(distance(d,key) for d in remaining)
        winners = [d for d in remaining if distance(d,key) == best]
        if len(winners) < len(remaining):
            groups.append(_minimum_changes(needs, winners))
            remaining = winners

    def gaps(row):
        delta = dict(zip(*row, strict=True))
        return tuple(distance(delta,key) for key in keys)

    rows = list(dict.fromkeys(row for group in reversed(groups) for row in group))
    rows.sort(key=gaps)
    selected = rows[:MAX_CHOICES]
    # 顾客偏好可能需要多改几项，始终留一个全局最少改动的方案供比较。
    if baseline[0] not in selected:
        selected[-1] = baseline[0]
    return selected


def _minimum_changes(needs, deltas):
    """先最少改项，再按不同改动组合展示。一个方案的所有值始终取自同一 SKU。"""
    width = min(map(len, deltas), default=0)
    if not width:
        return []
    groups = {}
    for delta in deltas:
        if len(delta) != width:
            continue
        fields = tuple(sorted(delta))
        target = tuple(delta[k] for k in fields)
        # 各量纲按相对变化比较，预算为零时以一元为基准。先压低最大让步，再比较总让步。
        gaps = tuple(abs(delta[k]-needs[k])/max(1,abs(needs[k])) for k in fields)
        groups.setdefault(fields, {})[target] = (max(gaps), sum(gaps), gaps, target)

    # 不让同一组合的多档报价占满屏幕。余下位置展示优先保住某一项的不同取舍。
    winners = [(min(rows.values()), fields) for fields,rows in groups.items()]
    winners.sort()
    selected = [(fields, score[-1]) for score, fields in winners[:MAX_CHOICES]]
    for index in range(width):
        for _, fields in winners:
            if len(selected) >= MAX_CHOICES:
                return selected
            score = min(groups[fields].values(), key=lambda s: (s[2][index], s))
            pair = (fields, score[-1])
            if pair not in selected:
                selected.append(pair)
    return selected


def options(needs, near, schema=None):
    """按原软件需求再过滤一次，不能用放宽硬件条件绕开软件门槛。"""
    if not near:
        return []
    software = ([needs["software"]] if needs.get("software") else []) + (needs.get("also_required") or [])
    if software:
        eligible, _, _, checks = joint_requirements(software, {k: {"specs":v[1]} for k,v in near.items()})
        if any(not check["verified_filter"] for check in checks):
            return []
        near = {key:near[key] for key in eligible}
    limits = bounds(needs)
    labels = rules(needs,schema or {})
    choices = []
    for fields, target in representatives(needs, [delta for delta,_ in near.values()]):
        changes = []
        for field, value in zip(fields, target, strict=True):
            name,unit,op = labels[field]
            label = f"{name} {limits[field]:,} → {value:,} {unit}".strip()
            changes.append(dict(field=field.split(":")[0], operator=op, previous=limits[field], value=value, label=label))
        row = dict(changes=changes, label="，".join(c["label"] for c in changes))
        if len(changes) == 1:
            row.update(changes[0])  # 保持旧版单项响应字段
        else:
            # 只展示用户原有的数值门槛，不把最低要求误写成配置实测值。
            kept = []
            for key,value in limits.items():
                if key in fields:
                    continue
                name, unit, op = labels[key]
                name = name.removesuffix("上限") if op=="lte" else name.removeprefix("最低")
                kept.append(f"{name} {'≤' if op=='lte' else '≥'} {value:,} {unit}".strip())
            row["kept"] = kept
        choices.append(row)
    keys = priority_order(needs)
    if choices and keys:
        first = choices[0]
        names = {k.split(":")[0]:name for k,(name,_,_) in labels.items()}
        for c in needs.get("filters",[]):
            if ":" in bound_key(needs,c):
                names[c["field"]] = next((f["label"] for f in (schema or {}).get("fields",[]) if f["key"]==c["field"]),c["field"])+"范围"
        changed = {c["field"] for c in first["changes"]}
        first["priority"] = keys[0] if len(keys) == 1 else keys
        if len(keys) == 1:
            name = names[keys[0]]
            first["ranking_note"] = (f"没有方案能保留{name}，首选方案对这项改动最小。"
                                     if keys[0] in changed else f"按你的偏好，优先展示保留{name}的方案。")
        else:
            order = " → ".join(names[k] for k in keys)
            relaxed = "、".join(names[k] for k in keys if k in changed)
            detail = f"首选仍需调整{relaxed}" if relaxed else "首选保留以上全部要求"
            first["ranking_note"] = f"优先顺序 · {order}。{detail}。"
    return choices


def offer(context, choices, alternatives):
    """客户端只回传随机编号。服务端保存选项、换款范围及短期有效期。"""
    rows = [dict(item, id=token_urlsafe(18)) for item in choices]
    if rows:
        # 界面展示实际生效的条件，不从助手文案反推预算或规格。
        rows[0]["applied"] = dict(category=context.category,budget_yuan=context.budget,
                                  filters=deepcopy(context.requirements.get("filters",[])))
        if context.requirements.get("brand"):
            rows[0]["applied"]["brand"] = context.requirements["brand"]
        if context.requirements.get("preferences"):
            rows[0]["applied"]["preferences"] = deepcopy(context.requirements["preferences"])
    context.adjustments = dict(snapshot=deepcopy(dict(context.requirements,budget_yuan=context.budget,category=context.category)), rows=rows, alternatives=alternatives, expires=int(time())+600)
    return rows


def current_options(context):
    """历史恢复、回执重试和实际点击共用校验。读取不会延长有效期或生成新编号。"""
    offer = context.adjustments
    if not offer:
        return {}
    remaining = int((offer["expires"] - time()) * 1000)
    if remaining <= 0:
        return {}
    if offer.get("snapshot") != dict(context.requirements,budget_yuan=context.budget,category=context.category):
        return {}
    rows = offer["rows"]
    return dict(adjustments=rows, adjustment_ttl_ms=remaining) if rows else {}


def present_options(context, result):
    """历史和重试只显示对应快照中的原选项。失效时仅保留当时的取舍说明。"""
    rows = result.pop("adjustments", None)
    labels = result.pop("adjustment_labels", None)
    if rows:
        labels = [row["label"] for row in rows]
    if not labels:
        return result
    view = current_options(context) if context else {}
    if (view and (not rows or rows == view["adjustments"])
            and labels == [row["label"] for row in view["adjustments"]]):
        result.update(view)
    else:
        result["answer"] += "\n当时的可选方案（需重新筛选）：" + " / ".join(labels)
    return result


def apply(context, key):
    rows = current_options(context).get("adjustments", ())
    row = next((r for r in rows if r["id"] == key), None)
    if not row:
        return None
    offer = context.adjustments
    changes = row.get("changes", [row])
    for change in changes:
        if change["field"]=="budget_yuan":
            context.budget = change["value"]
        else:
            for condition in context.requirements["filters"]:
                if condition["field"]==change["field"] and condition["operator"]==change["operator"]:
                    condition["value"] = change["value"]
    context.adjustments = {}
    return row["label"], offer["alternatives"]
