"""合成目录、单次选品决策 A/B。默认只校验本地归档；显式 --live 才访问付费模型。"""
import argparse
import asyncio
from collections import Counter
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
from statistics import median
import sys
from time import perf_counter

from openai import AsyncOpenAI
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT)]
from app.model.client import tool_options
from app.runtime.tool_result import Stop
from app.shopping.schemas import Search, Selection
from app.tools.catalog import Shopping
from app.tools.registry import shopping_tools
from evaluation.comparison.cases import DEV, FIELDS, HOLDOUT

PROMPT = """你是数码导购，只能依据当前目录。用户已选两款，按输入顺序在 show_products.skus 中保留这两款。
听取最后一句。先应用硬门槛，再判断取舍。只剩一款合格时，依据用排除另一款的字段。
若能判断，用 comparison 填推荐 SKU、决定选择的一个字段 field、偏好方向 direction（min 越小越好，max 越大越好）。
若不能判断，省略 comparison，unknown 只列最具体的缺失证据类型。电池能量不代表实测续航，标称参数不能证明实测表现。
focus 只列目录中相关字段。不要生成交易动作，不要写自由推荐文案。"""
ARCHIVE = ROOT / "docs/experiments/comparison"
CASES = {"dev": DEV, "holdout": HOLDOUT}


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def records(i, pair):
    rows = {"X": pair.left, "Y": pair.right}
    if i % 2:
        rows = dict(reversed(list(rows.items())))
    return rows


def evidence(rows, arm):
    fields = sorted(set().union(*rows.values()))
    legend = {k: FIELDS[k] for k in fields}
    if arm == "A":
        data = {s: {k: r.get(k) for k in fields} for s, r in rows.items()}
    else:
        data = {k: {s: r.get(k) for s, r in rows.items()} for k in fields}
    return dict(source="模拟商城商品规格", fields=legend, order=list(rows), values=data)


def setup_shop(rows):
    shop = Shopping(None, False, None, [])
    shop.search = Search(display_limit=2)
    shop.attributes.schemas = {"laptop": {"fields": [
        dict(key=k, label=label, unit=unit, dataType="NUMBER")
        for k, (label, unit) in FIELDS.items() if k != "price"
    ]}}
    for sku, row in rows.items():
        shop.models[sku] = sku
        shop.candidates[sku] = dict(
            sku=sku, name="电脑" + sku, category="laptop", yuan=row["price"], stock=2,
            specs={k: v for k, v in row.items() if k != "price"},
        )
    return shop


def requests(split):
    for i, pair in enumerate(CASES[split]):
        rows = records(i, pair)
        for branch, (question, expected) in enumerate((pair.first, pair.second)):
            for arm in ("AB" if (i + branch) % 2 == 0 else "BA"):
                messages = [
                    dict(role="system", content=PROMPT),
                    dict(role="user", content="帮我比较这两款在售笔记本，先别加购。"),
                    dict(role="assistant", content="已查到以下商品信息。"+dump(evidence(rows, arm))),
                    dict(role="user", content=question),
                ]
                yield dict(id=f"{i+1:02}-{branch+1}-{arm}", arm=arm, group=pair.category,
                           messages=messages, expected=expected, rows=rows)


def schema(first=False):
    spec = shopping_tools(Shopping(None, False, None, []))["show_products"].schema("show_products")
    if first:
        # 完整保留首轮部署时工具的顺序说明，仅用于复算首轮。
        spec["function"]["parameters"]["properties"]["skus"]["description"] = "从最推荐到次选排列，第一项为首选"
    return spec


def digest(split, first=False):
    return sha256(dump([schema(first), [asdict(p) for p in CASES[split]], list(requests(split))]).encode()).hexdigest()


def expectation(expected):
    if isinstance(expected, str):
        return dict(unknown=[expected])
    return dict(comparison=dict(zip(("sku", "field", "direction"), expected)))


async def score(job, args):
    """原始决策对照事先标注，再调用真实的卡片选择和渲染，独立读回最终推荐对象。"""
    rows, target = job["rows"], job["expected"]
    invalid = dict(raw=False, final=False, order_ok=False, decision_ok=False, status="invalid", rendered="")
    try:
        choice = Selection.model_validate(args)
    except ValidationError:
        return invalid
    raw = choice.comparison
    decision = (raw.sku, raw.field, raw.direction) if raw else None
    if isinstance(target, str):
        ok = decision is None and choice.unknown == [target]
    else:
        ok = decision == target and not choice.unknown
    order_ok = choice.skus == list(rows)
    if not order_ok:
        return {**invalid, "decision_ok": ok, "status": "order"}
    shop = setup_shop(rows)
    result = await shop.select(choice)
    if not isinstance(result, Stop) or result.reason != "answered" or shop.action:
        return {**invalid, "order_ok": True, "decision_ok": ok, "raw": ok, "status": "tool_rejected"}
    text = result.answer
    selected = [c["sku"] for c in shop.cards]
    recommendations = [s for s, marker in zip(selected, ("建议选第一款", "建议选第二款")) if marker in text]
    if isinstance(target, str):
        final = not recommendations and f"无法核实{target}。" in text
    else:
        sku, field, direction = target
        # 参考判断沿用题目原值，独立于生产逻辑，检查两张可见证据行和偏好方向。
        grounded = all(any(f.sku == s and f.field == field and f.display in text for f in shop.bindings)
                       for s in rows)
        best = (min if direction == "min" else max)(rows, key=lambda s: rows[s][field])
        final = recommendations == [sku] and best == sku and grounded and decision == target
    return dict(order_ok=True, decision_ok=ok, raw=ok, final=bool(final and selected == list(rows)), rendered=text,
                status="ok" if final else "mismatch")


def summarize(rows):
    out = {}
    for arm in "AB":
        subset = [r for r in rows if r["arm"] == arm]
        pairs = Counter(r["id"][:2] for r in subset if r["final"])
        out[arm] = dict(
            total=len(subset), raw=sum(r["raw"] for r in subset), final=sum(r["final"] for r in subset),
            order_ok=sum(r["order_ok"] for r in subset), decision_ok=sum(r["decision_ok"] for r in subset),
            both=sum(v == 2 for v in pairs.values()),
            passed_pairs=sorted(k for k,v in pairs.items() if v == 2),
            failures=[r["id"] for r in subset if not r["final"]],
            wrong_raw_passed=sum(not r["raw"] and r["final"] for r in subset),
            correct_raw_lost=sum(r["raw"] and not r["final"] for r in subset),
            tokens=sum(r["tokens"] for r in subset), median_ms=median(r["ms"] for r in subset),
        )
    return out


async def collect(path, split):
    client = AsyncOpenAI(api_key=os.environ["OPENAI_API_KEY"], base_url=os.environ["OPENAI_BASE_URL"],
                         max_retries=0, timeout=65)
    model = os.environ["OPENAI_MODEL_ID"]
    if not model.startswith("deepseek-") or client.base_url.host != "api.deepseek.com":
        raise ValueError("本实验固定使用已配置的 DeepSeek 模型")
    key = digest(split)
    done = load(path, split) if path.exists() else {}
    if any(r["configured"] != model for r in done.values()):
        raise ValueError("续跑不能切换模型")
    opts = tool_options(model, [schema()])
    gate = asyncio.Semaphore(3)

    async def one(job):
        if job["id"] in done:
            return
        async with gate:
            start = perf_counter()
            response = await client.chat.completions.create(
                model=model, temperature=0, max_tokens=420, messages=job["messages"], **opts)
            ms = round((perf_counter()-start)*1000)
            calls = response.choices[0].message.tool_calls or []
            args = None
            if len(calls) == 1 and calls[0].function.name == "show_products":
                try:
                    args = json.loads(calls[0].function.arguments)
                except json.JSONDecodeError:
                    pass
            item = dict(id=job["id"], configured=model, model=response.model, protocol=key,
                        tokens=response.usage.total_tokens, ms=ms, args=args)
            with path.open("a", encoding="utf-8") as f:
                f.write(dump(item)+"\n")
            print(item["id"], ms, flush=True)

    path.parent.mkdir(parents=True, exist_ok=True)
    async with client:
        todo = [j for j in requests(split) if j["id"] not in done]
        # 配置或余额失败时在首次请求停止，不并发刷接口。
        if todo:
            await one(todo[0])
        for i in range(1, len(todo), 3):
            await asyncio.gather(*(one(job) for job in todo[i:i+3]))


def load(path, split, first=False):
    rows = {}
    key = digest(split, first)
    expected_ids = {j["id"] for j in requests(split)}
    for line in path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        name = record["id"]
        if name in rows or name not in expected_ids or record["protocol"] != key:
            raise ValueError(f"重复记录、未知题目或题面变化 {name}")
        rows[name] = record
    return rows


async def replay(path, split, first=False):
    data = load(path, split, first)
    if len(data) != len(CASES[split])*4 or len({(d["model"],d["configured"]) for d in data.values()}) != 1:
        raise ValueError("记录不完整或版本不一致，不能合并计分")
    scored = []
    for job in requests(split):
        raw = data[job["id"]]
        record = await score(job, raw["args"])
        scored.append(dict(id=job["id"], arm=job["arm"], group=job["group"],
                           tokens=raw["tokens"], ms=raw["ms"], **record))
    return scored


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--first", action="store_true", help="按旧工具协议复核首轮，不重新付费调用")
    parser.add_argument("--live", action="store_true", help="访问配置的模型服务，产生费用。已有记录只补缺。")
    parser.add_argument("--split", choices=list(CASES), default="holdout")
    parser.add_argument("--file", type=Path, help="原始记录 jsonl 文件。实时模式请指定新的路径")
    parser.add_argument("--save", type=Path, help="另存逐题计分和汇总，供人工复核")
    args = parser.parse_args()
    if args.first and (args.live or args.split != "holdout"):
        parser.error("首轮只提供留出样例的离线归档")
    path = args.file or ARCHIVE / ("first.jsonl" if args.first else args.split + ".jsonl")
    if args.live:
        if not args.file:
            parser.error("模型实验必须指定 --file，避免误写历史归档")
        await collect(path, args.split)
    scored = await replay(path, args.split, args.first)
    summary = summarize(scored)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.save:
        with args.save.open("x", encoding="utf-8") as f:
            json.dump(dict(metrics=summary, results=scored), f, ensure_ascii=False, indent=2)
            f.write("\n")


if __name__ == "__main__":
    asyncio.run(main())
