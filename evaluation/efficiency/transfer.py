"""未参与调试的数值与证据题。每个分支分别向原协议、精简协议、精简加数值关系发起请求。"""

import argparse
import asyncio
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from evaluation.efficiency.cost import ARCHIVE, b, batch, one, usage
from evaluation.decision.results import changes

MODES = ("full", "short", "compact")


def tasks(split="transfer"):
    cases = b.read(HERE / (split + ".jsonl"))
    if len(cases) != 8 or len({c["id"] for c in cases}) != 8:
        raise ValueError("缺少独立复测样本")
    for i, case in enumerate(cases):
        cards = dict(X=case["left"], Y=case["right"])
        if i % 2:
            cards = dict(reversed(list(cards.items())))
        if len(case["branches"]) != 2:
            raise ValueError(case["id"])
        for j, branch in enumerate(case["branches"], 1):
            offset = (i + j) % len(MODES)
            for mode in MODES[offset:] + MODES[:offset]:
                yield dict(
                    id=f"{case['id']}-{j}-{mode}",
                    cards=cards,
                    initial=False,
                    reviewed=False,
                    branch=branch,
                    arm="plan",
                    mode=mode,
                )


async def run(path, live=False):
    jobs = list(tasks())
    data = await batch(jobs, path, one, live)
    scored = {k: [] for k in MODES}
    for job, r in zip(jobs, data, strict=True):
        grade = await b.score(job, r["args"])
        arm = job["mode"]
        scored[arm].append(
            dict(id=r["id"], arm=arm, tokens=r["usage"]["total_tokens"], ms=r["ms"], **grade)
        )
    result = b.summary(sum(scored.values(), []))
    for k in MODES:
        result[k]["usage"] = usage([r for r in data if r["id"].endswith("-" + k)])
        result[k]["changes"] = changes(scored["full"], scored[k])
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path)
    p.add_argument("--live", action="store_true")
    args = p.parse_args()
    if args.live and not args.out:
        p.error("付费模式应指定独立路径")
    print(json.dumps(asyncio.run(run(args.out or ARCHIVE / "transfer.jsonl", args.live)), indent=2))
