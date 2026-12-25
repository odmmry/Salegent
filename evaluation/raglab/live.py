"""在固定的自然问法上做真实模型实验。只发送实验问题和已审核片段，绝不传标准答案。"""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from time import perf_counter
from openai import AsyncOpenAI
from prepare import HERE, ROOT, digest

sys.path.insert(0, str(ROOT / "agent"))
from app.rag.guide_index import DATA, DOCS, PLATFORMS
from app.rag.guide_scope import resolve_scope
from app.rag.retrieval import encoder, rankings, visible_keys


def scope(question):
    names, releases, platforms = resolve_scope(question, [], "")
    product, = names
    release, = releases
    platform, = platforms or {"all"}
    return product, release, platform


REWRITE = """你是中文软件配置检索助手。只把问题改写为搜索词，保留原产品、版本、平台和约束。不可猜答案、补数字。只返回 JSON，query 为覆盖全部要求的一条检索语句，parts 为按诉求拆开的 1 到 3 条检索语句，每个元素为字符串。"""
RANK = """你是检索重排员。根据问题和候选的直接证据排序，优先覆盖所有不同诉求。仅返回 JSON，order 是按相关度递减的全部候选编号数组（不重不漏），selected 是能直接、完整回答的最少 1 到 2 个编号，依据不足时 selected 为空数组。编号是从 1 开始的整数。切勿借用外部知识。"""


def valid(kind, value, count):
    if not isinstance(value, dict):
        return False
    if kind == "rewrite":
        parts = value.get("parts")
        return (isinstance(parts, list) and 1 <= len(parts) <= 3 and
                all(isinstance(s, str) and 0 < len(s.strip()) <= 200 for s in [value.get("query"), *parts]))
    ids, selected = value.get("order"), value.get("selected")
    return (isinstance(ids, list) and isinstance(selected, list) and len(selected) <= 2
            and all(type(i) is int for i in ids+selected) and sorted(ids) == list(range(1, count+1))
            and len(set(selected)) == len(selected) and set(selected) <= set(ids))


async def run():
    model = os.environ["OPENAI_MODEL_ID"]
    bank = HERE / "questions.json"
    output = ROOT / ".tools/raglab/live"
    output.mkdir(exist_ok=True, parents=True)
    if encoder() is None:
        raise RuntimeError("需要本地 BGE 模型")
    gate = asyncio.Semaphore(3)
    fingerprints = {p.name:digest(p) for p in [bank, Path(__file__), DATA/"guides.json", DATA/"engines.json"]}
    async with AsyncOpenAI(max_retries=1, timeout=40) as client:
        async def ask(uid, kind, prompt, payload, keys=()):
            dest = output / f"{uid}-{kind}.json"
            if dest.exists():
                old = json.loads(dest.read_text())
                if old["model"] == model and old["hashes"] == fingerprints and old["keys"] == list(keys):
                    return
            async with gate:
                start = perf_counter()
                billed = 0
                for attempt in range(2):
                    try:
                        result = await client.chat.completions.create(model=model,
                            messages=[dict(role="system", content=prompt), dict(role="user", content=payload)],
                            response_format={"type":"json_object"}, temperature=0, max_tokens=1200)
                        billed += result.usage.total_tokens
                        data = json.loads(result.choices[0].message.content)
                        if valid(kind, data, len(keys)):
                            row = dict(model=model, keys=keys, hashes=fingerprints, data=data, tokens=billed,
                                       attempts=attempt+1, ms=round((perf_counter()-start)*1000, 2))
                            dest.write_text(json.dumps(row, ensure_ascii=False))
                            print(uid, kind, billed, flush=True)
                            return
                        print(uid, kind, "invalid", flush=True)
                    except Exception as exc:
                        print(uid, kind, type(exc).__name__, flush=True)
                        if getattr(exc, "status_code", 0) in (401,402,403):
                            raise SystemExit("模型服务未授权或余额不足，已停止")
                raise ValueError((uid,kind))
        tasks = []
        for uid,q,_ in json.loads(bank.read_text()):
            product,release,platform = scope(q)
            keys = rankings(q,product,release,platform=platform)["hybrid"][:10]
            if not keys or set(keys) != set(visible_keys(product,release,platform,None)):
                raise ValueError((uid,keys))
            choices = [f"{i}. {DOCS[k]['heading']} {DOCS[k]['text']}" for i,k in enumerate(keys,1)]
            tasks.append(ask(uid, "rewrite", REWRITE, q))
            tasks.append(ask(uid, "rank", RANK, q+"\n"+"\n".join(choices), keys))
        outcomes = await asyncio.gather(*tasks, return_exceptions=True)
        failures = [str(o) for o in outcomes if isinstance(o,Exception)]
        if failures:
            raise SystemExit(str(failures))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", required=True, action="store_true", help="使用已配置的模型，产生费用")
    parser.parse_args()
    asyncio.run(run())
