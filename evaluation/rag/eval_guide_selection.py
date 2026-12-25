"""重放 118 道原题和 24 道新构造问题，使用应用的真实检索与选证协议。只测首次检索、选证和校验。"""
import argparse
import asyncio
import json
import os
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from eval_guide_window import inputs
from eval_guide_context import ROOT, Consultation, GuideRequest, Citation, encoder, tool_options
from app.rag.guide_scope import resolve_scope

ARCHIVE = ROOT/"docs/experiments/guide-selection"
PROMPT = "你是数码选购助手。按用户原话核对已检索的厂商资料。仅调用 cite_guide，资料不足时返回空数组。"


def metrics(rows):
    positive = [r for r in rows if r["gold"]]
    negative = [r for r in rows if not r["gold"]]
    return dict(
        count=len(rows), positive=len(positive), negative=len(negative),
        covered=sum(set(r["gold"]) <= set(r["keys"]) for r in positive),
        exact=sum(set(r["gold"]) == set(r["accepted"]) for r in positive),
        wrong_evidence=sum(bool(r["accepted"]) for r in negative),
        unsupported=[r["id"] for r in negative if r["accepted"]],
        missed=[r["id"] for r in positive if set(r["accepted"]) != set(r["gold"])],
        invalid=[r["id"] for r in rows if r["status"] in ("invalid_call","invalid_citation")],
        calls=sum(bool(r["keys"]) for r in rows),
        input_tokens=sum(r["input_tokens"] for r in rows),
        output_tokens=sum(r["output_tokens"] for r in rows))


async def evaluate(client, model, path):
    if encoder() is None:
        raise RuntimeError("请先准备 BGE-small 权重")
    saved = json.loads(path.read_text()) if path.exists() else {}
    gate = asyncio.Semaphore(3)

    async def run(uid, question, gold, _, group):
        names, versions, _ = resolve_scope(question, [], "")
        product, = names
        version, = versions
        turn = Consultation(question, [], previous={}, include_supplements=False)
        args = GuideRequest(product=product,release=version,query=question)
        result = await turn.tool().invoke(args)
        row = dict(id=uid,group=group,question=question,keys=list(turn.offered),gold=gold,
                   selected=None,accepted=[],status=result.issue,input_tokens=0,output_tokens=0)
        if result.issue:
            return row
        tool = turn.tool().followup["cite_guide"]
        options = tool_options(model,[tool.schema("cite_guide")])
        messages = [
            dict(role="system",content=PROMPT),
            dict(role="user",content=question),
            dict(role="assistant",tool_calls=[dict(id="lookup",type="function",
                 function=dict(name="search_guide",arguments=args.model_dump_json()))]),
            dict(role="tool",tool_call_id="lookup",content=json.dumps(result.observation(),ensure_ascii=False))]
        signature = sha256(json.dumps([model,messages,options],ensure_ascii=False,sort_keys=True).encode()).hexdigest()
        if signature not in saved:
            if not client:
                raise ValueError(f"{uid} 请求改变，无法复用历史选证")
            async with gate:
                start = perf_counter()
                reply = await client.chat.completions.create(model=model,messages=messages,
                                                              temperature=0,max_tokens=180,**options)
                calls = reply.choices[0].message.tool_calls or []
                selected = None
                if len(calls)==1 and calls[0].function.name=="cite_guide":
                    try:
                        selected = Citation.model_validate_json(calls[0].function.arguments).ids
                    except ValueError:
                        pass
                saved[signature] = dict(selected=selected, input_tokens=reply.usage.prompt_tokens,
                                        output_tokens=reply.usage.completion_tokens,
                                        ms=round(1000*(perf_counter()-start),2))
                path.write_text(json.dumps(saved,ensure_ascii=False,sort_keys=True)+"\n")
        row.update(saved[signature])
        if row["selected"] is None:
            row["status"] = "invalid_call"
            return row
        outcome = await tool.invoke(Citation(ids=row["selected"]))
        row.update(accepted=[d["id"] for d in turn.cited],status=outcome.issue or "accepted")
        return row

    extra = json.loads((ROOT/"samples/software-guides-v1/selection_challenge.json").read_text())
    cases = list(inputs()) + [(uid, q, gold, None, "challenge") for uid, q, gold in extra]
    if len({item[0] for item in cases}) != len(cases):
        raise ValueError("题号必须唯一")
    return await asyncio.gather(*(run(*item) for item in cases))


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live",action="store_true",help="请求真实模型并消耗额度")
    parser.add_argument("--out",type=Path,default=ROOT/".tools/guide-selection")
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True,parents=True)
    if args.live:
        from openai import AsyncOpenAI
        model = os.environ["OPENAI_MODEL_ID"]
        async with AsyncOpenAI(timeout=40,max_retries=1) as client:
            rows = await evaluate(client,model,args.out/"model.json")
    else:
        model = json.loads((ARCHIVE/"metrics.json").read_text())["model"]
        rows = await evaluate(None,model,ARCHIVE/"model.json")
    report = dict(model=model,**{g:metrics([r for r in rows if r["group"]==g]) for g in ("study","regression","challenge")})
    (args.out/"metrics.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
    (args.out/"rows.jsonl").write_text("".join(json.dumps(r,ensure_ascii=False,sort_keys=True)+"\n" for r in rows))
    print(report)


if __name__=="__main__":
    asyncio.run(main())
