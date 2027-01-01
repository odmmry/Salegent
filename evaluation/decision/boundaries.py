"""保留原话和 SKU 顺序，将较贵配置的单价分别减一元、加一元。复用已归档的相等点。"""

from collections import Counter
from copy import deepcopy
import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evaluation.decision.audit import keys, normalized, solve
from evaluation.decision.bench import ARCHIVE, archive, cases, collect, replay


def altered():
    jobs = []
    for split in ("B", "reserve"):
        rules = keys(split)
        for job in cases(split):
            if job["category"] != "premium" or job["arm"] != "plan":
                continue
            rule = rules[job["id"].rsplit("-", 1)[0]]
            prices = {k: v["price"] for k, v in job["cards"].items()}
            dear = max(prices, key=prices.get)
            if max(prices.values()) - min(prices.values()) != rule["extra_yuan"]["value"]:
                raise ValueError("原样本未处在边界")
            for shift in (-1, 1):
                copy = deepcopy(job)
                copy["id"] += "-below" if shift < 0 else "-above"
                copy["cards"][dear]["price"] += shift
                winner = solve(copy["cards"], rule)
                field = rule["priorities"][0] if winner == dear else dict(field="price", direction="min")
                copy["branch"].update(expect=winner, **field)
                jobs.append(copy)
    return jobs


async def check(path):
    jobs = altered()
    args = archive(path, jobs)
    results = await replay(jobs, path)
    refs = {**keys("B"), **keys("reserve")}
    original = {}
    for split in ("B", "reserve"):
        rows = await replay(list(cases(split)), ARCHIVE / (split + ".jsonl"))
        original.update({r["id"]: r["visible"] for r in rows})
    triples = Counter()
    stats = Counter()
    failures = []
    for row in results:
        key, side = row["id"].rsplit("-", 1)
        target = refs[key.rsplit("-", 1)[0]]
        rule = (args[row["id"]]["args"] or {}).get("plan")
        stats["rules_match"] += int(normalized(rule) == normalized(target))
        stats[side + "_visible"] += int(row["visible"])
        stats["raw"] += int(row["raw"])
        stats["wrong_sku"] += int(row["wrong_sku"])
        stats["tokens"] += row["tokens"]
        triples[key] += int(row["visible"] and original[key])
        if not row["visible"]:
            failures.append(row["id"])
    return dict(
        total=len(results), **stats, triples_ok=sum(v == 2 for v in triples.values()), failures=failures
    )


async def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--live", action="store_true", help="额外 20 次付费请求，需另指定 --out")
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    if args.live:
        if not args.out:
            p.error("实时模式请使用新的 --out 路径")
        await collect(altered(), args.out)
    print(json.dumps(await check(args.out or ARCHIVE / "boundaries.jsonl"), indent=2))


if __name__ == "__main__":
    asyncio.run(main())
