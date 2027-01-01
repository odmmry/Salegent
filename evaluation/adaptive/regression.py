"""固定旧版 88 段五轮回归题。旧流程取上一版存档，新流程独立采集。"""

import argparse
import asyncio
import json
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evaluation.adaptive.run import loop, ARCHIVE
from evaluation.autonomy.report import grade, summary

SPLITS = ("novel", "wide", "holdout", "contrast")


async def one(job, saved, session):
    return await loop.one(job, saved, session, plans=True)


async def replay(path, live=False, unrestricted=False):
    if live and ARCHIVE.resolve() in path.resolve().parents:
        raise ValueError("请另存采集结果")
    with ExitStack() as stack:
        loop.offline_store(stack)
        if unrestricted:
            stack.enter_context(
                patch.object(loop.group_choice, "supports_plan", lambda shop: shop.shopping_plans)
            )
        jobs = [job for split in SPLITS for job in loop.tasks(split, ("plan",))]
        updated = await loop.batch(jobs, path, one, live, parallelism=8)
    by_id = {r["id"]: r for r in updated}
    same_requests = {}
    result = {}
    all_rows = {"previous": [], "plan": []}
    all_steps = {"previous": [], "plan": []}
    for split in SPLITS:
        original = split == "novel"
        arm = "agent" if original else "release"
        old = await loop.run(
            split,
            loop.ARCHIVE / (split + (".jsonl" if original else ".release.jsonl")),
            loop.ARMS if original else ("release",),
        )
        if not unrestricted and split in ("holdout", "contrast"):
            # 复跑同一条模型响应轨迹；每次都校验全部输入摘要、候选、工具和最终渲染。
            with ExitStack() as stack:
                loop.offline_store(stack)
                retained = await loop.batch(
                    list(loop.tasks(split, ("release",))),
                    loop.ARCHIVE / (split + ".release.jsonl"),
                    one,
                    False,
                )
            same_requests[split] = dict(
                dialogues=len(retained), calls=sum(len(t["steps"]) for r in retained for t in r["turns"])
            )
        by_id.update({r["id"]: r for r in old})
        samples = loop.b.read(loop.HERE / (split + ".jsonl"))
        result[split] = {}
        for mode, suffix in (("previous", arm), ("plan", "plan")):
            turns = []
            steps = []
            for c in samples:
                r = by_id[c["id"] + "-" + suffix]
                turns.extend(grade(c, r, split == "holdout"))
                steps.extend(s for t in r["turns"] for s in t["steps"])
            all_rows[mode].extend(turns)
            all_steps[mode].extend(steps)
            result[split][mode] = dict(**summary(turns), calls=len(steps), usage=loop.usage(steps))
    result["all"] = {
        mode: dict(**summary(rows), calls=len(all_steps[mode]), usage=loop.usage(all_steps[mode]))
        for mode, rows in all_rows.items()
    }
    result["same_requests"] = same_requests
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path)
    p.add_argument("--live", action="store_true")
    p.add_argument("--unrestricted", action="store_true", help="重放未加预算保护的中间版")
    args = p.parse_args()
    if args.live and not args.out:
        p.error("采集须指定独立文件")
    file = "unrestricted.jsonl" if args.unrestricted else "regression.jsonl"
    print(
        json.dumps(asyncio.run(replay(args.out or ARCHIVE / file, args.live, args.unrestricted)), indent=2)
    )
