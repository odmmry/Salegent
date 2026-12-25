"""在同一批候选上比较固定与按需扩展，分别记录模型选证和应用首次校验的结果。"""
import argparse
import asyncio
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
from time import perf_counter

from eval_guide_context import DATA, DOCS, ROOT, Consultation, Citation, choose, PROMPT
from eval_guide_context import evidence_packet
from app.rag.guide_policy import Focus, TOPICS
from app.rag.guide_scope import resolve_scope
from app.rag.retrieval import rankings, fuse, encoder

ARCHIVE = ROOT/"docs/experiments/guide-window"
QUERIES = ROOT/"evaluation/raglab/questions.json"
REWRITES = ROOT/"docs/experiments/retrieval-v2/live.json"


def decide(question, focus, ranked):
    """只看原话和检索结果，不能读取标注或模型之后选了哪些证据。"""
    if len(ranked) <= 3:
        return "small_pool"
    covered = set().union(*(TOPICS[k] for k in ranked[:3]))
    if focus.required - covered:
        return "missing_topic"
    if not focus.required or focus.open_question:
        return "unclear"
    # 一条明确的主题也可能掩盖第二个没有标签的问题。
    asks = [s for s in re.split("[?？]",question) if s.strip()]
    if len(asks) > len(focus.required):
        return "extra_question"
    return "covered"


def inputs():
    rewrites = json.loads(REWRITES.read_text())
    for uid,q,gold in json.loads(QUERIES.read_text()):
        yield uid,q,gold,rewrites[uid+"-rewrite"]["data"],"study"
    for suite in ("blind","holdout","engine_cases"):
        for uid,q,gold in json.loads((DATA/(suite+".json")).read_text()):
            yield uid,q,gold,None,"regression"


def prepare(q, rewrite):
    names, releases, platforms = resolve_scope(q, [], "")
    product, = names
    release, = releases
    platform, = platforms or {"all"}
    focus = Focus.from_question(q)
    def search(text):
        order = rankings(text,product,release,platform=platform)
        if order["hybrid"] and not order["dense"]:
            raise ValueError("向量分支不可用")
        return order["hybrid"]

    raw = search(q)
    routes = {"original":raw}
    if rewrite:
        single = search(rewrite["query"])
        parts = [search(s) for s in dict.fromkeys(rewrite["parts"])]
        routes.update(rewrite=single, combined=fuse(raw,single),
                      split=fuse(*parts), original_split=fuse(raw,*parts))
    ranked = focus.rerank(routes.get("combined",raw),6)
    reason = decide(q,focus,ranked)
    dynamic = ranked[:3] if reason in {"covered","small_pool"} else ranked
    return reason, {name:focus.rerank(order) for name,order in routes.items()}, {
        "fixed3":ranked[:3], "dynamic":dynamic, "fixed6":ranked}


async def assess(client,model,path):
    """同题同候选只请求一次，不同策略共享同一次模型输出，避免随机波动。"""
    queue = asyncio.Semaphore(3)
    saved = json.loads(path.read_text()) if path.exists() else {}
    if encoder() is None:
        raise RuntimeError("请先准备本地向量")
    async def run(uid,q,gold,rewrite,group):
        reason, routes, methods = prepare(q,rewrite)
        turn = Consultation(q,[],include_supplements=False)
        attempts = {}
        for keys in methods.values():
            signature = tuple(keys)
            if signature in attempts:
                continue
            if not keys:
                attempts[signature] = dict(selected=[], accepted=[], input_tokens=0,ms=0, status="empty")
                continue
            payload = [q,model,PROMPT,evidence_packet(keys,turn.focus),turn.tool().followup["cite_guide"].schema("cite_guide")]
            key = sha256(json.dumps(payload,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
            if key not in saved:
                if not client:
                    raise ValueError(f"{uid} 缺少与当前问题、候选和提示相符的模型记录")
                async with queue:
                    start = perf_counter()
                    answer = await choose(client,model,q,turn,keys)
                    saved[key] = dict(selected=answer["selected"],input_tokens=answer["input_tokens"],
                                      ms=round((perf_counter()-start)*1000,2))
                    path.write_text(json.dumps(saved,ensure_ascii=False,sort_keys=True)+"\n")
            attempt = saved[key]
            if attempt["selected"] is None:
                attempts[signature] = dict(**attempt,accepted=None,status="invalid_output")
                continue
            turn.offered = {k:DOCS[k] for k in keys}
            feedback = await turn.select(Citation(ids=attempt["selected"]))
            accepted = [d["id"] for d in turn.cited]
            attempts[signature] = dict(**attempt,accepted=accepted,status=getattr(feedback,"code","answered"))
        return dict(id=uid,group=group,question=q,gold=gold,reason=reason,routes=routes,
                    choices={name:dict(keys=keys,**attempts[tuple(keys)]) for name,keys in methods.items()})

    rows = await asyncio.gather(*(run(*args) for args in inputs()))
    return rows


def summary(rows):
    positives = [r for r in rows if r["gold"]]
    negatives = [r for r in rows if not r["gold"]]
    totals = {}
    for strategy in rows[0]["choices"]:
        def exact(r,stage):
            value = r["choices"][strategy][stage]
            return value is not None and set(value)==set(r["gold"])
        totals[strategy] = dict(
            expanded=sum(len(r["choices"][strategy]["keys"])>3 for r in rows),
            covered=sum(set(r["gold"])<=set(r["choices"][strategy]["keys"]) for r in positives),
            selected=sum(exact(r,"selected") for r in positives),
            accepted=sum(exact(r,"accepted") for r in positives),
            abstain=sum(exact(r,"selected") and bool(r["choices"][strategy]["keys"]) for r in negatives),
            no_candidates=sum(not r["choices"][strategy]["keys"] for r in negatives),
            wrong_evidence=sum(bool(r["choices"][strategy]["accepted"]) for r in negatives),
            lost_at_check=sum(exact(r,"selected") and not exact(r,"accepted") for r in positives),
            input_tokens=sum(r["choices"][strategy]["input_tokens"] for r in rows))
    return dict(count=len(rows),positives=len(positives),negative=len(negatives),
                reason=Counter(r["reason"] for r in rows),windows=totals,
                recall={k:sum(set(r["gold"])<=set(r["routes"][k]) for r in positives) for k in rows[0]["routes"]})


async def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live",action="store_true",help="使用真实模型并消耗额度，默认只重放")
    parser.add_argument("--out",type=Path,default=ROOT/".tools/window-study")
    args=parser.parse_args()
    args.out.mkdir(exist_ok=True,parents=True)
    model="deepseek-flash"
    if args.live:
        from openai import AsyncOpenAI
        async with AsyncOpenAI(timeout=35,max_retries=1) as client:
            rows=await assess(client,model,args.out/"model.json")
    else:
        rows=await assess(None,model,ARCHIVE/"model.json")
    report=dict(model=model,**{g:summary([r for r in rows if r["group"]==g]) for g in ("study","regression")})
    (args.out/"rows.jsonl").write_text("".join(json.dumps(row,ensure_ascii=False)+"\n" for row in rows))
    (args.out/"metrics.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
    print(report)


if __name__=="__main__":
    asyncio.run(main())
