"""控制变量实验。固定用户要求与目录事件，比较直接选、逐级选和只提规则。"""

import argparse
import asyncio
import json
from pathlib import Path
from random import Random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evaluation.adaptive.report import expected, ARCHIVE, HERE, loop
from evaluation.adaptive.catalog import NEW
from evaluation.autonomy.market import DEV, HELD
from evaluation.autonomy.snapshot import parse, valid_stages, body as choose_body
from evaluation.autonomy.report import solve
from app.shopping.group_choice import Rules
from pydantic import ValidationError

EXTRACT = """你是导购。只提取当前仍有效的数值门槛和偏好，未取消的继续沿用。库存由商城核对。
只输出 JSON，格式 {"limits":[{"field":"字段代码","op":"gt/gte/lt/lte/eq","value":数值}],"priorities":[{"field":"字段代码","direction":"min/max"}]}。价格用 price。硬要求不加入偏好，比较顺序必须完整。没有的列表用空数组。"""
MODES = ("direct", "staged", "rules")


def tasks():
    for split in ("final", "transfer"):
        for i, c in enumerate(loop.b.read(HERE / (split + ".jsonl"))):
            meta = {k: [label, unit] for k, label, unit, *_ in (DEV | HELD | NEW)[c["cat"]][2:]}
            products = {x["sku"]: dict(x) for x in c["products"]}
            order = list(products)
            Random("isolate/" + c["id"]).shuffle(order)
            first = expected(c, products)
            for turn in (4, 5):
                if turn == 5:
                    changes = (
                        dict(stock=0)
                        if c["change"] == "stock"
                        else dict(price=max(x["price"] for x in c["products"]) + 17)
                    )
                    products[first] = {**products[first], **changes}
                    if expected(c, products) == first:
                        raise ValueError("目录变动没有切换首选")
                user = dict(
                    history=[] if turn == 4 else [c["choose"]],
                    current=c["choose"] if turn == 4 else c["again"],
                    fields=meta,
                )
                offset = (i + turn) % 3
                for mode in MODES[offset:] + MODES[:offset]:
                    yield dict(
                        id=f"{c['id']}-{turn}-{mode}",
                        mode=mode,
                        user=user,
                        products=[products[k] for k in order],
                        split=split,
                        target=dict(limits=[c["limit"]], priorities=c["priorities"]),
                    )


def payload(job):
    if job["mode"] == "rules":
        return dict(
            model=loop.MODEL,
            temperature=0,
            thinking={"type": "disabled"},
            max_tokens=500,
            messages=[
                dict(role="system", content=EXTRACT),
                dict(role="user", content=loop.b.dump(job["user"])),
            ],
        )
    return choose_body(dict(mode=job["mode"], user=dict(job["user"], products=job["products"])))


async def one(job, saved, session):
    body = payload(job)
    signature = loop.api.digest([body, job["products"], job["target"]])
    if saved:
        if saved["protocol"] != signature:
            raise ValueError("对照输入已变动")
        return saved
    return dict(id=job["id"], protocol=signature, **await loop.query(session, body))


def execute(a, products):
    """独立执行一次模型给出的计划。不能补全漏掉的约束、偏好或猜测并列项。"""
    import operator

    ops = dict(gt=operator.gt, gte=operator.ge, lt=operator.lt, lte=operator.le, eq=operator.eq)
    try:
        plan = Rules.model_validate(a)
    except ValidationError:
        return None
    if len({p.field for p in plan.priorities}) != len(plan.priorities):
        return None
    left = []
    for x in products.values():
        if x["stock"] <= 0 or plan.budget_yuan is not None and x["price"] > plan.budget_yuan:
            continue
        data = dict(x["specs"], price=x["price"])
        if any(k.field not in data for k in [*plan.limits, *plan.priorities]):
            return None
        if all(ops[l.op](data[l.field], l.value) for l in plan.limits):
            left.append((x["sku"], data))
    for p in plan.priorities:
        if not left:
            return None
        best = (min if p.direction == "min" else max)(x[p.field] for _, x in left)
        left = [(sku, x) for sku, x in left if x[p.field] == best]
    return left[0][0] if len(left) == 1 else None


def grade(job, row):
    data = parse(row)
    products = {x["sku"]: x for x in job["products"]}
    winner, hits = solve(products, products, job["target"])
    mode = job["mode"]
    if mode == "rules":
        ok = execute(data, products) == winner
        return ok, ok and data == job["target"]
    ok = data.get("sku") == winner
    eligible = data.get("eligible_skus")
    strict = (
        ok
        and isinstance(eligible, list)
        and all(isinstance(k, str) for k in eligible)
        and sorted(eligible) == sorted(hits)
        and valid_stages(products, hits, job["target"], data)
    )
    return ok, strict if mode == "staged" else None


async def measure(path, live=False):
    if live and ARCHIVE.resolve() in path.resolve().parents:
        raise ValueError("请使用新路径")
    jobs = list(tasks())
    rows = await loop.batch(jobs, path, one, live, parallelism=6)
    result = {}
    for split in ("final", "transfer", "all"):
        result[split] = {}
        for mode in MODES:
            pairs = [
                (j, r)
                for j, r in zip(jobs, rows, strict=True)
                if j["mode"] == mode and (split == "all" or j["split"] == split)
            ]
            tests = {j["id"]: grade(j, r) for j, r in pairs}
            result[split][mode] = dict(
                n=len(tests),
                ok=sum(a for a, _ in tests.values()),
                strict=None if mode == "direct" else sum(b for _, b in tests.values()),
                failures=[k for k, (ok, _) in tests.items() if not ok],
                usage=loop.usage([r for _, r in pairs]),
            )
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path)
    p.add_argument("--live", action="store_true")
    args = p.parse_args()
    if args.live and not args.out:
        p.error("实际采集须指定独立文件")
    print(json.dumps(asyncio.run(measure(args.out or ARCHIVE / "isolation.jsonl", args.live)), indent=2))
