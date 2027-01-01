"""比较发布策略和旧版。请求完全相同时复用一次响应，计算两组分别部署需要的 Token。"""

import argparse
from contextlib import nullcontext
from unittest.mock import patch
import asyncio
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from evaluation.efficiency.cost import ARCHIVE, api, b, batch, one, usage, payload, jobs
from evaluation.efficiency import transfer
from evaluation.decision.audit import normalized, solve, keys
from evaluation.decision.results import changes
from app.shopping import display_protocol


def inputs(split):
    if split in ("replica", "transfer"):
        return [
            dict(j, id=j["id"].removesuffix("full") + "plan")
            for j in transfer.tasks(split)
            if j["mode"] == "full"
        ]
    return jobs(split)


def references(split):
    if split in ("replica", "transfer"):
        return {
            f"{r['id']}-{k}": v
            for r in b.read(HERE / (split + ".rules.jsonl"))
            for k, v in enumerate(r["branches"], 1)
        }
    return keys(split)


def requests(tasks):
    # 按样本交替。只有内容、顺序和模型完全相同时才可共用。
    for i, j in enumerate(tasks):
        full = dict(j, mode="full", id=j["id"].removesuffix("plan") + "full")
        compact = dict(j, mode="adaptive", id=j["id"].removesuffix("plan") + "adaptive")
        if b.dump(payload(full)) == b.dump(payload(compact)):
            yield full
        else:
            yield from ([full, compact] if i % 2 else [compact, full])


async def measure(tasks, refs, sources):
    counts = {}
    group = {}
    for arm, records in sources.items():
        rows = []
        wrong_rules = []
        for job, item in zip(tasks, records, strict=True):
            args = item["args"]
            ref = refs[job["id"].removesuffix("-plan")]
            if (solve(job["cards"], ref) if ref else "unknown") != job["branch"]["expect"]:
                raise ValueError("条件与预期选择不一致 " + job["id"])
            grade = await b.score(job, args)
            if ref:
                try:
                    exact = normalized((args or {}).get("plan")) == normalized(ref)
                except (TypeError, ValueError, KeyError, ArithmeticError, AttributeError):
                    exact = False
                if not exact:
                    wrong_rules.append(job["id"])
            rows.append(
                dict(
                    id=job["id"],
                    arm=arm,
                    tokens=item["tokens"] if "tokens" in item else item["usage"]["total_tokens"],
                    ms=item["ms"],
                    **grade,
                )
            )
        group[arm] = rows
        counts[arm] = b.summary(rows)[arm]
        counts[arm].update(rule_misses=wrong_rules)
        if all("usage" in x for x in records):
            counts[arm]["usage"] = usage(records)
    counts["changes"] = changes(
        *[[dict(row, id=row["id"] + "-" + key) for row in rows] for key, rows in group.items()]
    )
    counts["lost"] = {
        f: [a["id"] for a, c in zip(group["full"], group["adaptive"]) if a[f] and not c[f]]
        for f in ("intent", "raw", "reason", "visible")
    }
    return counts


async def run(split, path, live=False):
    splits = ["B", "reserve"] if split == "original" else [split]
    tasks = [job for s in splits for job in inputs(s)]
    refs = {k: v for s in splits for k, v in references(s).items()}
    with (
        patch.object(display_protocol, "multiple_quantities", lambda _: False)
        if split == "original"
        else nullcontext()
    ):
        unique = list(requests(tasks))
        records = {r["id"]: r for r in await batch(unique, path, one, live)}
    full = [records[j["id"].removesuffix("plan") + "full"] for j in tasks]
    adaptive = [records.get(j["id"].removesuffix("plan") + "adaptive", r) for j, r in zip(tasks, full)]
    result = await measure(tasks, refs, dict(full=full, adaptive=adaptive))
    result["shared"] = 2 * len(tasks) - len(unique)
    if split == "original":
        # 用最终规则回放同一批次，相同请求共用同一响应。旧版新增一题和退步一题仍单独报告。
        ids = {j["id"] for j in requests(tasks)}
        release = [
            a if j["id"].removesuffix("plan") + "adaptive" in ids else f
            for j, f, a in zip(tasks, full, adaptive)
        ]
        for j, sample in zip(tasks, release, strict=True):
            signature = api.digest([payload(dict(j, mode="adaptive")), j["branch"]])
            if signature != sample["protocol"]:
                raise ValueError("发布策略缺少相同请求 " + j["id"])
        result["release"] = await measure(tasks, refs, dict(full=full, adaptive=release))
        result["release"]["shared"] = 2 * len(tasks) - len(ids)
    return result


async def historical(split):
    """旧题只复用请求指纹一致的记录，按发布逻辑逐条选择。"""
    if split == "transfer":
        await transfer.run(ARCHIVE / "transfer.jsonl")
        saved = {r["id"]: r for r in b.read(ARCHIVE / "transfer.jsonl")}
        old = {j["id"]: saved[j["id"].removesuffix("plan") + "full"] for j in inputs(split)}
        lean = {j["id"]: saved[j["id"].removesuffix("plan") + "compact"] for j in inputs(split)}
    else:
        await b.replay(
            jobs(split) if split == "boundaries" else list(b.cases(split)), b.ARCHIVE / (split + ".jsonl")
        )
        old = {r["id"]: r for r in b.read(b.ARCHIVE / (split + ".jsonl"))}
        lean = {r["id"]: r for r in await batch(jobs(split), ARCHIVE / (split + ".jsonl"), one, False)}
    selected = []
    shared = 0
    tasks = inputs(split)
    for j in tasks:
        req = payload(dict(j, mode="adaptive"))
        if b.dump(req) == b.dump(payload(dict(j, mode="full"))):
            selected.append(old[j["id"]])
            shared += 1
        elif b.dump(req) == b.dump(payload(dict(j, mode="compact"))):
            selected.append(lean[j["id"]])
        else:
            raise ValueError("无相同协议的模型记录 " + j["id"])
    refs = (
        references(split)
        if split != "boundaries"
        else {
            j["id"].removesuffix("-plan"): {**keys("B"), **keys("reserve")}[j["id"].split("-plan")[0]]
            for j in tasks
        }
    )
    result = await measure(tasks, refs, dict(full=[old[j["id"]] for j in tasks], adaptive=selected))
    result["shared"] = shared
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "split", choices=["original", "replica", "B", "reserve", "combo", "transfer", "boundaries"]
    )
    p.add_argument("--live", action="store_true")
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    current = args.split in ("original", "replica")
    if args.live and (not args.out or not current):
        p.error("只允许 original、replica 指定 --out 后采集")
    print(
        json.dumps(
            asyncio.run(
                run(args.split, args.out or ARCHIVE / (args.split + ".paired.jsonl"), args.live)
                if current
                else historical(args.split)
            ),
            indent=2,
        )
    )
