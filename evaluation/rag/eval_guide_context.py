"""固定模型、问法、工具和证据格式，只改变可见上下文。默认离线，--live 才会调用模型。"""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))
from app.rag.consult import Citation, Consultation, GuideRequest
from app.rag.guide_policy import labels
from app.rag.guide_index import DOCS, DATA, PLATFORMS
from app.rag.guide_scope import mentioned, versions, resolve_scope
from app.rag.retrieval import encoder
from app.model.client import tool_options

STRATEGIES = ("full", "scoped", "top3")
PROMPT = ("按用户原话核对产品、版本和开发平台。UE 和虚幻引擎指 Unreal Engine，Unity 6000.0 即 6.0。"
          "只通过 cite_guide 提交能完整回答的最少依据，至多两条。缺少直接依据时传空数组。")


def evidence_packet(keys, focus, docs=DOCS, platforms=PLATFORMS):
    """冻结第 37、47 轮实验的旧输入格式，避免改变已存模型记录的含义。"""
    return dict(passages=[dict(id=k, product=docs[k]["product"], release=docs[k]["release"],
                               platform=platforms[k], heading=docs[k]["heading"],
                               topics=labels(focus.topics[k]), text=docs[k]["text"]) for k in keys],
                requested_topics=labels(focus.required),
                instruction="调用 cite_guide。按原话选能完整回答的最少段落，区分版本、平台、主机与虚拟机、内存与显存。缺依据时提交空数组。")


async def candidates(question):
    product, = mentioned(question)
    release, = versions(question)
    _, _, platforms = resolve_scope(question, [], product)
    if len(platforms) > 1:
        raise ValueError("多平台问题需要先澄清")
    platform = next(iter(platforms), "all")
    scoped = [k for k, doc in DOCS.items() if doc["product"].casefold() == product
              and doc["release"].casefold() == release and PLATFORMS[k] in {"all", platform}]
    consult = Consultation(question, [], include_supplements=False)
    await consult.search(GuideRequest(product=product, release=release, query=question))
    return consult, dict(full=list(DOCS), scoped=scoped, top3=list(consult.offered)[:3])


async def choose(client, model, question, consult, keys):
    packet = evidence_packet(keys, consult.focus)
    text = json.dumps(packet, ensure_ascii=False, separators=(",", ":"))
    row = dict(count=len(keys), characters=len(text))
    if not client:
        return row
    tool = consult.tool().followup["cite_guide"].schema("cite_guide")
    response = await client.chat.completions.create(
        model=model, messages=[dict(role="system", content=PROMPT),
                              dict(role="user", content=question+"\n"+text)],
        temperature=0, max_tokens=160, **tool_options(model, [tool]))
    calls = response.choices[0].message.tool_calls or []
    row.update(input_tokens=response.usage.prompt_tokens, selected=None)
    if len(calls) == 1 and calls[0].function.name == "cite_guide":
        try:
            ids = Citation.model_validate_json(calls[0].function.arguments).ids
        except ValueError:
            return row
        if set(ids) <= set(keys):
            row["selected"] = ids
    return row


async def evaluate(client, model):
    path = DATA / "engine_cases.json"
    cases = json.loads(path.read_text())
    if encoder() is None:
        raise RuntimeError("请先运行 scripts/fetch-embeddings")
    semaphore = asyncio.Semaphore(2)

    async def run(index, case):
        name, question, target = case
        consult, groups = await candidates(question)
        if not set(target) <= set(groups["scoped"]) or not set(groups["top3"]) <= set(groups["scoped"]):
            raise ValueError(f"{name} 范围不一致")
        results = {}
        # 轮换顺序以免所有题都先做同一种策略。三组都只评一次选证，包含没有候选的请求。
        for n in range(len(STRATEGIES)):
            strategy = STRATEGIES[(index+n) % len(STRATEGIES)]
            keys = groups[strategy]
            async with semaphore:
                row = await choose(client, model, question, consult, keys)
            if target:
                row["covered"] = set(target) <= set(keys)
            if client:
                row["correct"] = row["selected"] is not None and sorted(row["selected"]) == sorted(target)
            results[strategy] = row
        return dict(case=name, target=target, results=results)

    rows = await asyncio.gather(*(run(i, case) for i, case in enumerate(cases)))
    totals = {}
    for strategy in STRATEGIES:
        group = [r["results"][strategy] for r in rows]
        totals[strategy] = dict(covered=sum(r.get("covered", False) for r in group),
                                characters=sum(r["characters"] for r in group))
        if client:
            totals[strategy].update(input_tokens=sum(r["input_tokens"] for r in group),
                                    correct=sum(r["correct"] for r in group),
                                    correct_abstentions=sum(r["correct"] for r in group if "covered" not in r))
    files = [path, DATA/"engines.json", DATA/"guides.json", DATA/"topics.json", Path(__file__)]
    files.extend(ROOT/"agent/app/rag"/name for name in
                 ("guide_index.py", "guide_policy.py", "guide_scope.py", "consult.py", "retrieval.py"))
    return dict(model=model, sections=len(DOCS), count=len(rows), answerable=sum(bool(r["target"]) for r in rows),
                digests={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
                totals=totals, results=rows)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="调用真实模型，会产生费用")
    parser.add_argument("--out", type=Path, default=ROOT/".tools/eval/guide-context.json")
    args = parser.parse_args()
    if args.live:
        from openai import AsyncOpenAI
        async with AsyncOpenAI(timeout=30, max_retries=1) as client:
            report = await evaluate(client, os.environ["OPENAI_MODEL_ID"])
    else:
        report = await evaluate(None, None)
    args.out.parent.mkdir(exist_ok=True, parents=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n")
    print(report["totals"])


if __name__ == "__main__":
    asyncio.run(main())
