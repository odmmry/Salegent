"""按同一份用户策略和初始目录独立跑两个版本，默认仅重放。"""

import argparse
import asyncio
from contextlib import ExitStack
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from evaluation.autonomy import run as loop
from evaluation.adaptive.users import cases, next_turn
from evaluation.adaptive.catalog import NEW

ARCHIVE = loop.b.ROOT / "docs/experiments/adaptive"


async def one(job, saved, session):
    c = job["customer"]
    return await loop.one(
        job,
        saved,
        session,
        next_user=lambda rows: next_turn(c, rows),
        plans=job["arm"] == "plan",
        categories=NEW if c["cat"] in NEW else None,
    )


async def run(inputs, path, live=False):
    if live and (ARCHIVE.resolve() in path.resolve().parents or path.resolve() == inputs.resolve()):
        raise ValueError("不可覆盖归档或题库")
    rows = cases(loop.b.read(inputs), {"final.jsonl": 32, "transfer.jsonl": 16}.get(inputs.name, 8))
    jobs = tasks(rows)
    with ExitStack() as stack:
        loop.offline_store(stack)
        return await loop.batch(jobs, path, one, live, parallelism=8)


def tasks(rows):
    jobs = []
    for i, c in enumerate(rows):
        for arm in ("previous", "plan")[:: 1 if i % 2 else -1]:
            jobs.append(
                dict(
                    id=c["id"] + "-" + arm,
                    arm=arm,
                    seed=c["id"],
                    held=c["cat"] in loop.HELD,
                    products=c["products"],
                    customer=c,
                    script=[None] * 6,
                )
            )
    return jobs


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--inputs", type=Path, default=HERE / "final.jsonl")
    p.add_argument("--out", type=Path)
    p.add_argument("--live", action="store_true")
    args = p.parse_args()
    if args.live and not args.out:
        p.error("重新采集须指定独立文件")
    rows = asyncio.run(run(args.inputs, args.out or ARCHIVE / "final.jsonl", args.live))
    print(len(rows), loop.usage([s for r in rows for t in r["turns"] for s in t["steps"]]))
