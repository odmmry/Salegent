"""将发布版与冻结轨迹逐次比对。只补采模型输入发生变化或新增的步骤。"""

import argparse
import asyncio
from contextlib import ExitStack, nullcontext
import os
from pathlib import Path
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evaluation.adaptive.run import ARCHIVE, HERE, NEW, next_turn, loop, tasks
from evaluation.adaptive.report import stats
from evaluation.adaptive.regression import SPLITS
from evaluation.autonomy.report import grade, summary
from evaluation.efficiency.cost import client


def data():
    for split in ("final", "transfer"):
        cases = loop.b.read(HERE / (split + ".jsonl"))
        frozen = loop.b.read(ARCHIVE / (split + ".jsonl"))
        yield split, cases, [job for job in tasks(cases) if job["arm"] == "plan"], frozen
    frozen = loop.b.read(ARCHIVE / "regression.jsonl")
    for split in SPLITS:
        cases = loop.b.read(loop.HERE / (split + ".jsonl"))
        yield split, cases, list(loop.tasks(split, ("plan",))), frozen


async def measure(path, live=False):
    if live and (ARCHIVE.resolve() in path.resolve().parents or path.exists()):
        raise ValueError("补采须使用新路径")
    deltas = [] if live else loop.b.read(path)
    extra = {r["id"]: r for r in deltas}
    diff = {}
    dynamic = []
    five = []
    five_steps = []
    counters = {"five": [0, 0], "six": [0, 0]}
    with ExitStack() as stack:
        loop.offline_store(stack, original=False)
        async with client() if live else nullcontext() as session:
            for split, cases, jobs, frozen in data():
                by_id = {r["id"]: r for r in frozen}
                rows = []
                for case, j in zip(cases, jobs, strict=True):
                    k = j["id"]
                    before = by_id[k]
                    base = extra.get(k, before)
                    market = prepare(j)
                    if before["protocol"] != loop.api.digest([j, market.items, market.meta, loop.MODEL]):
                        raise ValueError("场景变化")
                    moving = "customer" in j
                    row = await loop.one(
                        j,
                        None,
                        session,
                        plans=True,
                        reuse=base,
                        next_user=(lambda rows: next_turn(case, rows)) if moving else None,
                        categories=NEW if case["cat"] in NEW else None,
                    )
                    if not live and row != base:
                        raise ValueError("回放差异 " + k)
                    calls = [s for t in row["turns"] for s in t["steps"]]
                    changed = [
                        i + 1
                        for i, (l, r) in enumerate(zip(before["turns"], row["turns"], strict=True))
                        if l != r
                    ]
                    added = sum(
                        s not in before["turns"][i]["steps"]
                        for i, t in enumerate(row["turns"])
                        for s in t["steps"]
                    )
                    n = counters["six" if moving else "five"]
                    n[0] += len(calls)
                    n[1] += added
                    if changed:
                        diff[k] = dict(turns=changed, new_calls=added)
                        if live:
                            deltas.append(row)
                    if moving:
                        rows.extend([by_id[case["id"] + "-previous"], row])
                    else:
                        five.extend(grade(case, row, split == "holdout"))
                        five_steps.extend(calls)
                if rows:
                    dynamic.append((cases, rows))
    if live:
        lines = "".join(loop.b.dump(x) + "\n" for x in deltas)
        if os.environ["OPENAI_API_KEY"] in lines:
            raise ValueError("记录中含凭据")
        path.write_text(lines)
    elif set(extra) != set(diff) or len(extra) != len(deltas):
        raise ValueError("差分记录存在多余项目")
    combined = stats([c for cs, _ in dynamic for c in cs], [r for _, rs in dynamic for r in rs])
    return dict(
        changed=diff,
        calls_and_new=counters,
        six=combined,
        five=dict(**summary(five), calls=len(five_steps), usage=loop.usage(five_steps)),
    )


def prepare(job):
    case = job.get("customer", {})
    return loop.Market(
        job["seed"], job["held"], job.get("products"), categories=NEW if case.get("cat") in NEW else None
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--live", action="store_true")
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    if args.live and not args.out:
        p.error("须指定独立文件")
    print(json.dumps(asyncio.run(measure(args.out or ARCHIVE / "changes.jsonl", args.live)), indent=2))
