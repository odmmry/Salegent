"""独立读回规则和结果。题面标签及这里的运算只用于事后分析，不参与请求或商品展示。"""

import argparse
from collections import Counter
from decimal import Decimal
from pathlib import Path
import asyncio
import json
import operator
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evaluation.decision.bench import ARCHIVE, HERE, archive, cases, read, replay, summary

OPERATORS = {
    "lt": operator.lt,
    "lte": operator.le,
    "gt": operator.gt,
    "gte": operator.ge,
    "eq": operator.eq,
}


def num(v):
    return Decimal(str(v))


def normalized(plan):
    if not isinstance(plan, dict):
        return None
    hard = sorted((x["field"], x["op"], num(x["value"])) for x in plan.get("limits", []))
    ranked = [(x["field"], x["direction"]) for x in plan.get("priorities", [])]
    extra = plan.get("extra_yuan")
    return hard, ranked, (extra["op"], num(extra["value"])) if extra else None


def solve(cards, plan):
    hard, ranked, extra = normalized(plan)
    remaining = [
        s
        for s, fields in cards.items()
        if all(OPERATORS[op](num(fields[k]), value) for k, op, value in hard)
    ]
    if not remaining:
        return "none"
    if len(remaining) == 1:
        return remaining[0]
    for key, direction in ranked:
        values = {s: num(cards[s][key]) for s in remaining}
        if len(set(values.values())) == 1:
            continue
        best = (min if direction == "min" else max)(remaining, key=values.get)
        at = {s: num(cards[s]["price"]) for s in remaining}
        cheapest = min(remaining, key=at.get)
        if extra and at[best] > at[cheapest] and not OPERATORS[extra[0]](at[best] - at[cheapest], extra[1]):
            return cheapest
        return best
    return "tie"


def keys(split):
    return {
        f"{pair['id']}-{i}": branch
        for pair in read(HERE / (split.split("_")[0] + ".rules.jsonl"))
        for i, branch in enumerate(pair["branches"], 1)
    }


async def analyze(split, path):
    jobs = list(cases(split, initial=split == "A"))
    data = archive(path, jobs)
    results = await replay(jobs, path)
    refs = keys(split)
    counts = Counter()
    categories = {}
    mismatches = []
    for job, result in zip(jobs, results):
        name = job["id"]
        ref = refs[name.rsplit("-", 1)[0]]
        target = job["branch"]["expect"]
        if (solve(job["cards"], ref) if ref else "unknown") != target:
            raise ValueError("标注不能独立求得预期结果 " + name)
        group = categories.setdefault((job["arm"], job["category"]), Counter())
        group.update(n=1, raw=int(result["raw"]), visible=int(result["visible"]))
        if job["arm"] != "plan" or not ref:
            continue
        plan = (data[name]["args"] or {}).get("plan")
        counts["numeric"] += 1
        try:
            same = normalized(plan) == normalized(ref)
            chosen = solve(job["cards"], plan) if plan else "absent"
        except (KeyError, TypeError, ValueError, ArithmeticError):
            same, chosen = False, "invalid"
        counts["exact_rules"] += int(same)
        counts["rules_solve"] += int(chosen == target)
        counts["rules_and_raw"] += int(same and result["raw"])
        counts["different_rules_raw_ok"] += int(not same and result["raw"])
        counts["exact_rules_raw_wrong"] += int(same and not result["raw"])
        counts["right_raw_lost"] += int(result["raw"] and not result["visible"])
        if not same:
            mismatches.append(name)
    return dict(
        results=summary(results),
        numeric=dict(counts),
        different=mismatches,
        by_group={k + ":" + g: dict(c) for (k, g), c in categories.items()},
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("split", choices=["A", "A_retry", "B", "reserve", "combo"])
    parser.add_argument("--file", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            asyncio.run(analyze(args.split, args.file or ARCHIVE / (args.split + ".jsonl"))), indent=2
        )
    )
