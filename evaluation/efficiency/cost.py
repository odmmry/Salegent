"""前期消融，比较完整与试验版工具协议。发布策略见 production.py。首次采集只允许写入独立目录。"""

import asyncio
import json
import os
from pathlib import Path
from time import perf_counter
import sys
import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evaluation.decision import bench as b
from evaluation.decision import journey as api
from evaluation.decision.boundaries import altered
from app.shopping.display_protocol import guidance, display_schema
from evaluation.efficiency import pilot

ARCHIVE = b.ROOT / "docs/experiments/efficiency"
MODEL = api.MODEL


def client():
    if (
        not os.getenv("OPENAI_API_KEY")
        or os.getenv("OPENAI_MODEL_ID") != MODEL
        or os.getenv("OPENAI_BASE_URL", "").rstrip("/") not in {api.ORIGIN, api.ORIGIN + "/v1"}
    ):
        raise ValueError("请配置 DeepSeek Flash")
    return httpx.AsyncClient(
        headers={"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]},
        trust_env=False,
        follow_redirects=False,
        timeout=60,
    )


async def query(session, body):
    for trial in range(3):
        started = perf_counter()
        try:
            result = await api.request(session, body)
            return dict(**result, ms=round((perf_counter() - started) * 1000), retries=trial)
        except httpx.TransportError:
            if trial == 2:
                raise
            await asyncio.sleep(1 + trial)


def usage(steps):
    items = [step["usage"] for step in steps]
    fields = ("prompt_tokens", "completion_tokens", "total_tokens", "prompt_cache_hit_tokens")
    if not all(r["prompt_tokens"] + r["completion_tokens"] == r["total_tokens"] for r in items):
        raise ValueError("Token 账目不一致")
    return {k: sum(r[k] for r in items) if all(k in r for r in items) else None for k in fields}


async def batch(jobs, path, run, live, *, parallelism=3):
    ids = [j["id"] for j in jobs]
    if len(ids) != len(set(ids)):
        raise ValueError("任务号重复")
    if live and ARCHIVE.resolve() in path.resolve().parents:
        raise ValueError("另存后再归档")
    records = b.read(path) if path.exists() else []
    saved = {r["id"]: r for r in records}
    if len(saved) != len(records) or not set(saved) <= set(ids):
        raise ValueError("多余或重复记录")
    if len(saved) != len(ids) and not live:
        raise ValueError("归档不完整")
    lock = asyncio.Semaphore(parallelism)

    async def one(job, session=None):
        key = job["id"]
        async with lock:
            row = await run(job, saved.get(key), session)
            if key not in saved:
                line = b.dump(row)
                if os.environ["OPENAI_API_KEY"] in line:
                    raise ValueError("记录中含凭据")
                with path.open("a", encoding="utf8") as f:
                    f.write(line + "\n")
            return row

    if live:
        path.parent.mkdir(exist_ok=True, parents=True)
        async with client() as session:
            return await asyncio.gather(*(one(j, session) for j in jobs))
    return [await one(j) for j in jobs]


def jobs(split):
    return [x for x in (altered() if split == "boundaries" else b.cases(split)) if x["arm"] == "plan"]


def payload(job):
    shop = b.setup_shop(job["cards"])
    shop.compact_display = True  # 评测显式指定协议，不依赖服务器环境
    shop.question = job["branch"]["q"]
    request = b.request(job)
    if job.get("mode") == "full":
        return dict(model=MODEL, **request.pop("extra_body"), **request)
    if job.get("mode") == "adaptive":
        request["messages"][0]["content"] = b.BASE + "\n" + guidance(shop)
        request["tools"] = [b.shopping_tools(shop)["show_products"].schema("show_products")]
        return dict(model=MODEL, **request.pop("extra_body"), **request)
    request["messages"][0]["content"] = b.BASE + "\n" + pilot.guidance(shop)
    observation = request["messages"][2]
    prefix, _, facts = observation["content"].partition("{")
    facts = json.loads("{" + facts)
    if job.get("mode") != "short":
        facts.update(
            pilot.comparisons(
                job["branch"]["q"], facts.get("price_gap_yuan"), pilot.has_price_context(shop.question, [])
            )
        )
    observation["content"] = prefix + b.dump(facts)
    request["tools"] = [
        display_schema(request["tools"][0], True, pilot.has_price_context(shop.question, []), shop.question)
    ]
    return dict(model=MODEL, **request.pop("extra_body"), **request)


def output(message):
    calls = message.get("tool_calls", [])
    if len(calls) == 1 and calls[0]["function"]["name"] == "show_products":
        try:
            return json.loads(calls[0]["function"]["arguments"])
        except json.JSONDecodeError:
            pass
    return None


async def one(job, saved, session):
    body = payload(job)
    signature = api.digest([body, job["branch"]])
    if saved:
        if saved["protocol"] != signature:
            raise ValueError("题目或协议发生了变化 " + job["id"])
        return saved
    reply = await query(session, body)
    return dict(id=job["id"], protocol=signature, args=output(reply.pop("message")), **reply)


async def assess(split, path, live=False):
    tasks = jobs(split)
    data = await batch(tasks, path, one, live)
    base = "A_retry" if split == "A" else split
    previous = b.archive(
        b.ARCHIVE / (base + ".jsonl"), tasks if split == "boundaries" else list(b.cases(base))
    )
    sides = []
    for source in ([previous[j["id"]] for j in tasks], data):
        rows = []
        for job, r in zip(tasks, source, strict=True):
            grade = await b.score(job, r["args"])
            rows.append(
                dict(
                    id=r["id"],
                    arm="plan",
                    ms=r["ms"],
                    tokens=r.get("tokens") or r["usage"]["total_tokens"],
                    **grade,
                )
            )
        sides.append(rows)
    old, new = sides
    return dict(
        full=b.summary(old)["plan"],
        compact=b.summary(new)["plan"],
        usage=usage(data),
        lost={
            field: [a["id"] for a, c in zip(old, new) if a[field] and not c[field]]
            for field in ("intent", "raw", "reason", "visible")
        },
    )


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("split", choices=["A", "B", "reserve", "boundaries", "combo"])
    p.add_argument("--live", action="store_true")
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    if args.live and not args.out:
        p.error("付费模式必须指定 --out")
    print(
        json.dumps(
            asyncio.run(assess(args.split, args.out or ARCHIVE / (args.split + ".jsonl"), args.live)),
            ensure_ascii=False,
            indent=2,
        )
    )
