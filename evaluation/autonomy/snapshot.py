"""隔离模型决策。相同六款原始数据、上下文和输出预算，保留缺货项，不传商城排名或标准答案。"""

import argparse
import asyncio
import json
from pathlib import Path
from random import Random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evaluation.autonomy.run import ARCHIVE, HERE, MODEL, api, b, batch, query, usage
from evaluation.autonomy.market import DEV, HELD
from evaluation.autonomy.report import solve

PROMPT = """你是导购。根据顾客原话选一款。最新六款商品见当轮快照，沿用未明确取消的硬要求与偏好；缺货不能入选。相同指标再按次偏好选择。只使用已知信息，不交易。只输出一个 JSON 对象。"""
SIMPLE = '只写 {"sku":"你选择的商品编号"}。'
STRUCTURED = """先分别核对库存、预算与硬条件，列出全部合格项。按用户的优先级比较合格项，只有打平才比较下一项。严格输出 {"eligible_skus":["合格编号"],"priorities":[{"field":"字段代码","direction":"min 或 max"}],"sku":"最终选择的编号"}。价格字段 price。"""


STAGED = """按比较顺序提交结构化结果。eligible_skus 列出所有通过硬条件和库存检查的商品。对每个优先级依次填 stages，每项给出 field、direction(min 或 max)、best(该项在当前集合中的最优值)、remaining(等于最优值的全部商品编号)。第一项同分者必须全部保留，下一项只在上一项保留的商品中比较，不得把已经淘汰的低价商品带回来。即使只剩一个也写全偏好。最终 sku 必须在最后一组中。价格代码 price。格式 {"eligible_skus":[...],"stages":[{"field":"字段代码","direction":"max","best":数值,"remaining":[...]}],"sku":"商品编号"}。"""


def jobs(split="wide", modes=("direct", "plan", "staged")):
    for n, c in enumerate(b.read(HERE / (split + ".jsonl"))):
        products = {x["sku"]: dict(x) for x in c["products"]}
        order = list(products)
        Random("audit/" + c["seed"]).shuffle(order)
        for i, t in enumerate(c["turns"]):
            for key, delta in t.get("changes", {}).items():
                products[key].update(delta)
            if i < 3 or i == 3 and c["id"].endswith("b"):
                continue
            meta = {k: [label, unit] for k, label, unit, *_ in {**DEV, **HELD}[c["cat"]][2:]}
            user = dict(
                history=[row["q"] for row in c["turns"][:i]],
                current=t["q"],
                fields=meta,
                products=[dict(products[x]) for x in order],
            )
            for mode in modes[:: 1 if (i + n) % 2 else -1]:
                key = (c["seed"] if i == 3 else c["id"]) + "-" + str(i + 1)
                yield dict(id=key + "-" + mode, user=user, mode=mode)


def body(job):
    extra = {"direct": SIMPLE, "plan": STRUCTURED, "staged": STAGED}[job["mode"]]
    return dict(
        model=MODEL,
        temperature=0,
        thinking={"type": "disabled"},
        max_tokens=500,
        messages=[
            dict(role="system", content=PROMPT + extra),
            dict(role="user", content=b.dump(job["user"])),
        ],
    )


async def one(job, saved, session):
    payload = body(job)
    sig = api.digest(payload)
    if saved:
        if sig != saved["protocol"]:
            raise ValueError("快照发生变化")
        return saved
    return dict(id=job["id"], protocol=sig, **await query(session, payload))


def parse(row):
    try:
        data = json.loads(row["message"].get("content") or "")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def valid_stages(products, eligible, target, reply):
    rows = reply.get("stages")
    if not isinstance(rows, list) or len(rows) != len(target["priorities"]):
        return False
    left = eligible
    for r, rule in zip(rows, target["priorities"]):
        if not isinstance(r, dict) or any(r.get(k) != v for k, v in rule.items()):
            return False
        field = rule["field"]
        values = {
            k: products[k]["price"] if field == "price" else products[k]["specs"][field] for k in left
        }
        best = (min if rule["direction"] == "min" else max)(values.values())
        left = {k for k, v in values.items() if v == best}
        submitted = r.get("remaining")
        if (
            r.get("best") != best
            or not isinstance(submitted, list)
            or not all(isinstance(s, str) for s in submitted)
            or sorted(submitted) != sorted(left)
        ):
            return False
    return True


async def measure(path, live=False, split="wide"):
    tasks = list(jobs(split))
    rows = await batch(tasks, path, one, live, parallelism=6)
    cases = {c["id"]: c for c in b.read(HERE / (split + ".jsonl"))}
    results = {}
    for mode in ("direct", "plan", "staged"):
        stats = {}
        records = []
        for j, r in zip(tasks, rows, strict=True):
            if j["mode"] != mode:
                continue
            records.append(r)
            ref, index, _ = j["id"].split("-")
            target = cases[ref if index == "5" else ref + "a"]["turns"][int(index) - 1]
            products = {x["sku"]: x for x in j["user"]["products"]}
            winner, eligible = solve(products, products, target)
            reply = parse(r)
            ok = reply.get("sku") == winner
            submitted = reply.get("eligible_skus")
            exact = (
                isinstance(submitted, list)
                and all(isinstance(x, str) for x in submitted)
                and sorted(submitted) == sorted(eligible)
            )
            stats[ref] = dict(
                correct=ok,
                first=winner == next(iter(products)),
                cheapest=winner == min(products, key=lambda s: products[s]["price"]),
                eligible=exact,
                strict=ok
                and exact
                and (
                    valid_stages(products, eligible, target, reply)
                    if mode == "staged"
                    else reply.get("priorities") == target["priorities"]
                ),
            )
        if len(stats) * 2 != 3 * len(cases):
            raise ValueError("重复或缺失的快照")
        results[mode] = dict(
            n=len(stats),
            correct=sum(x["correct"] for x in stats.values()),
            first=sum(x["first"] for x in stats.values()),
            cheapest=sum(x["cheapest"] for x in stats.values()),
            final=sum(x["correct"] for k, x in stats.items() if len(k) == 4),
            both=sum(
                v["correct"] and stats[k[:-1] + "b"]["correct"] for k, v in stats.items() if k.endswith("a")
            ),
            misses=[k for k, v in stats.items() if not v["correct"]],
            usage=usage(records),
        )
        if mode != "direct":
            results[mode].update(
                eligible=sum(x["eligible"] for x in stats.values()),
                strict=sum(x["strict"] for x in stats.values()),
            )
    return results


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--live", action="store_true")
    p.add_argument("--out", type=Path)
    p.add_argument("--split", choices=["wide", "novel"], default="wide")
    args = p.parse_args()
    if args.live and (not args.out or ARCHIVE.resolve() in args.out.resolve().parents):
        p.error("请指定独立输出文件")
    print(
        json.dumps(
            asyncio.run(
                measure(args.out or ARCHIVE / (args.split + ".snapshot.jsonl"), args.live, args.split)
            ),
            indent=2,
        )
    )
