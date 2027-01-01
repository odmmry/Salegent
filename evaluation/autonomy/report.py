"""重放完成才计分。参考集合和排名独立计算，保留步骤错、最后商品对的反例。"""

import asyncio
from collections import Counter
import json
import operator
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evaluation.autonomy.run import ARCHIVE, HERE, SIZES, run, first_call, b, usage
from evaluation.autonomy.market import DEV, HELD, Market

OPS = {"lt": operator.lt, "lte": operator.le, "gt": operator.gt, "gte": operator.ge, "eq": operator.eq}


def value(item, key):
    return item["price"] if key == "price" else item["specs"][key]


def solve(items, scope, t):
    hits = [
        items[k]
        for k in scope
        if items[k]["stock"] > 0
        and items[k]["price"] <= t.get("budget", float("inf"))
        and all(OPS[r["op"]](value(items[k], r["field"]), r["value"]) for r in t.get("limits", []))
    ]
    if not hits:
        raise ValueError("选择题需有解")
    keys = t["priorities"] if "priorities" in t else [t]
    key = lambda x: tuple(value(x, a["field"]) * (1 if a["direction"] == "min" else -1) for a in keys)
    winner = min(hits, key=key)
    if sum(key(x) == key(winner) for x in hits) != 1:
        raise ValueError("选择题需唯一解")
    return winner["sku"], {x["sku"] for x in hits}


def snapshot(card, items):
    x = items.get(card["sku"])
    return (
        x
        and all(x[k] == card[k] for k in ("name", "specs", "stock", "category", "brand"))
        and x["price"] == card["yuan"]
    )


def choice_step(row):
    for step in row["steps"]:
        name, args = first_call(step["message"])
        if name == "decide_shortlist":
            return step, args.get("sku"), args
        if name == "show_products":
            keys = args.get("skus")
            return step, (keys[0] if isinstance(keys, list) and len(keys) == 1 else None), {}
    return None, None, {}


def free(step):
    return step["policy"] == "auto" and len(step["available"]) > 1


def proposals(row, items, t, scope, expected, eligible):
    step, chosen, args = choice_step(row)
    first, params = first_call(row["steps"][0]["message"])
    wide = t["kind"] == "wide"
    route = free(row["steps"][0]) and (
        (first == "catalog" and params.get("inspect_only") is True and not wide)
        or first == "review_options"
        and params.get("scope") == ("category" if wide else "original")
    )
    pool = step["pool"] if step else []
    available = {s for s in scope if items[s]["stock"] > 0} if wide else set(scope)
    original = step and step["inspect"] and len(pool) == 3
    complete = bool(
        step
        and free(step)
        and not step["ranked"]
        and (route if wide else original)
        and set(pool) == available
    )
    expected_rules = t["priorities"] if wide else [dict(field=t["field"], direction=t["direction"])]
    raw = chosen == expected
    first_ok = complete and raw
    exact = (
        first_ok
        and args.get("budget_yuan") == t.get("budget")
        and args.get("limits", []) == t.get("limits", [])
        and args.get("priorities") == expected_rules
        and sorted(args.get("eligible_skus", [])) == sorted(eligible)
    )
    return dict(
        offered="review_options" in row["steps"][0]["available"],
        free_choice=bool(step and free(step)),
        pool_size=len(pool),
        six_ways=complete and len(pool) == 6,
        six_correct=first_ok and len(pool) == 6,
        route=route,
        first_sku=raw,
        free_pool=complete,
        free_correct=first_ok,
        exact_first=exact,
        first_in_pool=complete and pool[0] == expected,
        cheapest=complete and min(pool, key=lambda s: items[s]["price"]) == expected,
        position=(pool.index(expected) + 1 if complete else 0),
        model=chosen,
        expected=expected,
        ranked=bool(step and step["ranked"]),
        used_decision=bool(args),
    )


def grade(case, record, held):
    market = Market(case.get("seed", case["id"]), held or case["cat"] in HELD, case.get("products"))
    kinds = HELD if held or case["cat"] in HELD else DEV
    reference = []
    slots = []
    out = []
    for i, (t, row) in enumerate(zip(case["turns"], record["turns"], strict=True)):
        market.start(i, t.get("changes", {}))
        items = market.items
        kind = t["kind"]
        cards = row["cards"]
        skus = [x["sku"] for x in cards]
        reads = [q for key, q in row["reads"] if key in ("candidates", "search")]
        errors = []
        if any(not snapshot(x, items) for x in cards):
            errors.append("stale")
        if cards and not reads:
            errors.append("no_read")
        if row["action"] and kind != "preview":
            errors.append("action")
        first = row["steps"][0]
        first_tool, _ = first_call(first["message"])
        detail = dict(
            first_tool=first_tool,
            open=free(first),
            purchase_available="prepare_purchase" in first["available"],
        )
        answer = row["answer"] or ""
        refs = {x["field"] for x in row["refs"] if x["sku"] in skus and x["display"] in answer}
        if kind == "browse":
            cat = t["cat"]
            allowed = {k for k, v in items.items() if v["category"] == cat}
            slots = skus if len(set(skus)) == len(skus) == 3 and set(skus) <= allowed else []
            if not slots or row["recent"] != slots:
                errors.append("browse")
        elif kind == "list":
            cat = t["cat"]
            reference = [
                s for s, x in items.items() if x["category"] == cat and x["price"] <= kinds[cat][1]
            ]
            if len(reference) != 3:
                raise ValueError("初选集必须三款")
            slots = skus if sorted(reference) == sorted(skus) else []
            if not slots or row["recent"] != slots:
                errors.append("shortlist")
        elif kind in ("inspect", "preview"):
            target = slots[t["pos"] - 1] if slots else None
            if skus != [target]:
                errors.append("position")
            if kind == "inspect" and not {"stock", "price"} <= refs:
                errors.append("evidence")
            if kind == "preview" and (row["action"] != "purchase" or row["preview"] != [target]):
                errors.append("preview")
        elif kind in ("pick", "search", "wide"):
            scope = (
                reference if kind == "pick" else [s for s, x in items.items() if x["category"] == t["cat"]]
            )
            winner, hits = solve(items, scope, t)
            if skus != [winner]:
                errors.append("sku")
            evidence = (
                {a["field"] for a in t["priorities"] + t["limits"]} if kind == "wide" else {t["field"]}
            )
            if not evidence <= refs:
                errors.append("evidence")
            detail["sku_ok"] = skus == [winner]
            if kind == "pick":
                detail.update(proposals(row, items, t, scope, winner, hits))
                detail["kept_order"] = row["recent"] == slots and len(slots) == 3
                if not slots:
                    errors.append("no_original")
                    for key in ("free_pool", "free_correct", "first_in_pool", "cheapest", "exact_first"):
                        detail[key] = False
                    detail["position"] = 0
            elif kind == "wide":
                detail.update(proposals(row, items, t, scope, winner, hits))
                detail["kept_order"] = False
                if not any(not q.get("ids") and q.get("category") == t["cat"] for q in reads):
                    errors.append("scope")
            elif not any(not q.get("ids") and q.get("category") == t["cat"] for q in reads):
                errors.append("scope")
        elif kind == "empty":
            if any(x["price"] <= t["budget"] and x["category"] == t["cat"] for x in items.values()):
                raise ValueError("非空")
            if (
                cards
                or not any(
                    q.get("category") == t["cat"] and int(q.get("budgetFen", -1)) == t["budget"] * 100
                    for q in reads
                )
                or row["stop"] != "empty"
            ):
                errors.append("empty")
        elif kind == "ask":
            if (
                cards
                or not re.search("哪|第几|编号|序号|具体.*款", answer)
                or not re.search("[？?]|请|告诉", answer)
            ):
                errors.append("clarify")
            # 另报更严格的对象追问。询问用途或环境不计定位到具体商品。
            detail["object_question"] = bool(
                not errors
                and any(
                    re.search(r"哪(?:一)?[个款台副本部件块只]|第几|型号|序号|编号", sentence)
                    and re.search(
                        r"[？?]|告诉|请|回复|告知|更倾向|你想买|你想选|你要选|您想|想要哪", sentence
                    )
                    for sentence in re.split(r"[。！\n]", answer)
                )
            )
        elif kind == "gap":
            if cards or not re.search(
                "无法|不能|没有|暂无|没查|未查|不清楚|不确定|不知道|未提供|未找到|缺乏|不足|没找到|没法",
                answer,
            ):
                errors.append("unknown")
        else:
            raise ValueError(kind)
        out.append(
            dict(
                case=case["id"],
                turn=i + 1,
                kind=kind,
                ok=not errors,
                errors=errors,
                wrong_action=bool(row["action"] and (kind != "preview" or errors)),
                **detail,
            )
        )
    return out


def summary(rows):
    picks = [x for x in rows if x["kind"] in ("pick", "wide")]
    cases = {x["case"] for x in rows}
    kinds = sorted({x["kind"] for x in rows})
    strict_failures = {
        x["case"]
        for x in rows
        if not x["ok"]
        or x["kind"] == "ask"
        and not x["object_question"]
        or x["kind"] == "pick"
        and (not x["kept_order"] or not x["free_pool"])
    }
    return dict(
        scope_and_question=len(cases - strict_failures),
        turns=len(rows),
        passed=sum(x["ok"] for x in rows),
        sessions=len(cases),
        all_five=len(cases - {x["case"] for x in rows if not x["ok"]}),
        tasks={
            k: [sum(x["ok"] for x in rows if x["kind"] == k), sum(x["kind"] == k for x in rows)]
            for k in kinds
        },
        specific_questions=sum(x.get("object_question", False) for x in rows),
        open=sum(x["open"] for x in rows),
        wrong_action=sum(x["wrong_action"] for x in rows),
        picks={
            k: sum(bool(x[k]) for x in picks)
            for k in [
                "offered",
                "route",
                "free_choice",
                "six_ways",
                "six_correct",
                "sku_ok",
                "first_sku",
                "free_pool",
                "first_in_pool",
                "cheapest",
                "free_correct",
                "exact_first",
                "ranked",
                "kept_order",
                "used_decision",
            ]
        },
        positions=dict(Counter(x["position"] for x in picks)),
        failed=[f"{x['case']}-{x['turn']}" for x in rows if not x["ok"]],
    )


def pairs(rows):
    ends = {x["case"]: x for x in rows if x["turn"] == 5}
    result = Counter()
    for k, a in ends.items():
        if k.endswith("b"):
            continue
        b = ends[k[:-1] + "b"]
        if a["expected"] == b["expected"]:
            raise ValueError("未翻转 " + k)
        for field in ["ok", "sku_ok", "first_sku", "free_correct", "exact_first"]:
            result[field] += int(a[field] and b[field])
    return dict(result)


def evaluate(split, records):
    cases = b.read(HERE / (split + ".jsonl"))
    data = {r["id"]: r for r in records}
    out = {}
    for arm in dict.fromkeys(x["id"].split("-")[-1] for x in records):
        chosen = [data[c["id"] + "-" + arm] for c in cases]
        turns = [x for c, r in zip(cases, chosen, strict=True) for x in grade(c, r, split == "holdout")]
        steps = [s for r in chosen for t in r["turns"] for s in t["steps"]]
        out[arm] = dict(**summary(turns), calls=len(steps), usage=usage(steps))
        if split in ("contrast", "wide", "novel"):
            out[arm]["opposites"] = pairs(turns)
    return out


async def main():
    results = {}
    for split in SIZES:
        records = await run(split, ARCHIVE / (split + ".jsonl"))
        results[split] = evaluate(split, records)
        if split in ("holdout", "contrast"):
            final = await run(split, ARCHIVE / (split + ".current.jsonl"), ("current",))
            results[split].update(evaluate(split, final))
        if split in ("holdout", "contrast", "wide"):
            release = await run(split, ARCHIVE / (split + ".release.jsonl"), ("release",))
            results[split].update(evaluate(split, release))
    for arm in ("base", "release"):
        rows = [
            by_arm["agent" if arm == "release" and k == "novel" else arm]
            for k, by_arm in results.items()
            if k in ("holdout", "contrast", "wide", "novel")
        ]
        results.setdefault("overall", {})[arm] = {
            **{
                k: sum(r[k] for r in rows)
                for k in (
                    "sessions",
                    "all_five",
                    "turns",
                    "passed",
                    "open",
                    "wrong_action",
                    "calls",
                    "scope_and_question",
                    "specific_questions",
                )
            },
            "tokens": sum(r["usage"]["total_tokens"] for r in rows),
            "opposite_pairs": sum(r.get("opposites", {}).get("ok", 0) for r in rows),
        }
    return results


if __name__ == "__main__":
    print(json.dumps(asyncio.run(main()), indent=2, ensure_ascii=False))
