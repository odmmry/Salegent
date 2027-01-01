"""按相同分支配对比较。所有统计只读本地模型归档。"""

import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evaluation.decision.audit import analyze
from evaluation.decision.bench import ARCHIVE, cases, replay, summary, follow_up
from evaluation.decision.boundaries import check


def changes(group_a, group_b):
    def index(rows):
        return {r["id"].rsplit("-", 1)[0]: r for r in rows}

    a, b = index(group_a), index(group_b)
    if a.keys() != b.keys() or len(a) != len(group_a) or len(b) != len(group_b):
        raise ValueError("两组题目不一致或重复")
    return {
        k: dict(
            gained=sum(not a[t][k] and b[t][k] for t in a), lost=sum(a[t][k] and not b[t][k] for t in a)
        )
        for k in ("intent", "raw", "visible")
    }


async def report():
    stages = {}
    rows = []
    for split in ("A", "A_retry", "B", "reserve", "combo"):
        path = ARCHIVE / (split + ".jsonl")
        stages[split] = await analyze(split, path)
        if split in ("B", "reserve"):
            rows.extend(await replay(list(cases(split)), path))
    for arm in ("gap", "hint"):
        rows.extend(await replay(follow_up(arm), ARCHIVE / f"{arm}.jsonl"))
    arms = {k: [r for r in rows if r["arm"] == k] for k in ("direct", "gap", "hint", "plan")}
    delta = {k: changes(arms[k], arms["plan"]) for k in ("direct", "gap", "hint")}
    return dict(
        held_out=summary(rows),
        paired_changes=delta,
        stages=stages,
        boundary=await check(ARCHIVE / "boundaries.jsonl"),
    )


if __name__ == "__main__":
    print(json.dumps(asyncio.run(report()), ensure_ascii=False, indent=2))
