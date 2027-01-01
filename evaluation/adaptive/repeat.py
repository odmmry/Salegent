"""在修复后从空会话另跑 48 段，不复用中间版响应。旧对照仍使用原始采集。"""

import argparse
import asyncio
from contextlib import ExitStack
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evaluation.adaptive.run import loop, ARCHIVE, HERE, tasks, one
from evaluation.adaptive.report import stats


async def repeat(path, live=False):
    if live and ARCHIVE.resolve() in path.resolve().parents:
        raise ValueError("实际采集须指定新路径")
    datasets = {split: loop.b.read(HERE / (split + ".jsonl")) for split in ["final", "transfer"]}
    samples = sum(datasets.values(), [])
    jobs = [j for j in tasks(samples) if j["arm"] == "plan"]
    with ExitStack() as stack:
        loop.offline_store(stack, original=False)
        rows = await loop.batch(jobs, path, one, live, parallelism=8)
    baseline = [
        r
        for split in datasets
        for r in loop.b.read(ARCHIVE / (split + ".jsonl"))
        if r["id"].endswith("-previous")
    ]
    return {s: stats(cs, baseline + rows) for s, cs in {**datasets, "all": samples}.items()}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--live", action="store_true")
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    if args.live and not args.out:
        p.error("采集须另存")
    print(json.dumps(asyncio.run(repeat(args.out or ARCHIVE / "repeat.jsonl", args.live)), indent=2))
