"""对《文明 6》空证据个案做配对重放。默认只使用缓存，不修改原始实验。"""
import argparse
import asyncio
from copy import deepcopy
import json
import os

import httpx

import eval_answer_verify as v
from eval_bge_ablation import Focus, index, rt
from eval_candidate_scale import catalog, expanded_sources

base = v.base
OUT = base.ROOT/".tools/raglab/empty-citation"
CASE = "s289070-1"
REPEATS = 5


def rank_check(row):
    """固定同一百段，复核排名、主题识别和原始范围。"""
    records = expanded_sources()
    texts, tags, cases = catalog(records[0]+records[1])
    scoped = next(c for c in cases if c.id==CASE)
    pool = row["pool"]
    model = rt.encoder()
    if not model:
        raise RuntimeError("缺少本地 BGE 模型")
    extra = index(texts,model)
    key, = row["gold"]
    report = {}
    for name,q,keys in (("original",row["question"],pool),
                        ("synonym",row["question"].replace("图形卡","显卡"),pool),
                        ("scoped",row["question"],scoped.pool)):
        ranks = rt.rank_candidates(q,keys,extra)
        if set(ranks["dense"])!=set(keys):
            raise RuntimeError("向量检索缺失")
        focus = Focus(Focus.from_question(q).required,topics=tags)
        top = focus.rerank(ranks["hybrid"],limit=6)
        if name=="original" and top!=row["methods"]["topic"]["top"]:
            raise ValueError("归档排名不一致")
        report[name] = dict(pool=len(keys),topics=sorted(focus.required),
                            ranks={k:order.index(key)+1 if key in order else None for k,order in ranks.items()},
                            final_rank_in_six=top.index(key)+1 if key in top else None)
    return report


async def inputs(row, chunks):
    """按指纹核对三个历史请求，之后仅改变复核请求。"""
    uid = CASE+"-E"
    query = row["question"]
    six = row["methods"]["topic"]["top"]
    sel = await base.request(None,uid,"select",base.payload("select",query,six,chunks,legacy=True))
    if base.selected("select",json.loads(sel["text"]),six):
        raise ValueError("原始选证并非空集")
    answer = await base.request(None,uid,"answer",base.payload("answer",query,[],chunks,legacy=True))
    wrong = answer["text"]
    original = v.verification_payload(query,[],chunks,wrong,explicit=False,independent=False)
    saved = await base.request(None,uid,"verify",original,cache_dir=v.OUT)
    print("原复核",saved["text"],flush=True)
    versions = {}
    for explicit in (False,True):
        for neutral in (False,True):
            body = deepcopy(original)
            if explicit:
                body["messages"][1]["content"] = query+"\n资料数量：0\n可用资料：[]\n待核实答复\n"+wrong
            if neutral:
                body["messages"][0]["content"] = v.LEGACY_VERIFY.replace("你是中文商品配置顾问，直接用规格清单回答问题。","")
            name = ("explicit" if explicit else "blank")+("_neutral" if neutral else "")
            versions[name] = (body,[])
    rule = deepcopy(original)
    rule["messages"][0]["content"] += "\n若问题与待核实答复之间没有资料行，任何引用编号都无效。此时必须返回 "+'{"action":"revise","missing":true,"items":[]}。'
    versions["rule"] = (rule,[])
    versions["irrelevant_six"] = (v.verification_payload(query,six,chunks,wrong,explicit=False,independent=False),six)
    # 正向对照使用同一次实验 D 组当时选中的六条，不将答案标签发给模型。
    rank = await base.request(None,CASE+"-D","rank",base.payload("rank",query,row["pool"],chunks,legacy=True))
    good = base.selected("rank",json.loads(rank["text"]),row["pool"])
    versions["relevant_six"] = (v.verification_payload(query,good,chunks,wrong,explicit=False,independent=False),good)
    return versions,json.loads(wrong)["items"]


async def run(live):
    chunks,cases = base.dataset(48)
    case = next(c for c in cases if c["id"]==CASE)
    versions,items = await inputs(case,chunks)
    retrieval = rank_check(case)
    print(retrieval,flush=True)
    OUT.mkdir(exist_ok=True,parents=True)
    gate = asyncio.Semaphore(5)
    async def probe(client, name, attempt):
        body,keys = versions[name]
        async with gate:
            response = await base.request(client,name+"-"+str(attempt),"verify",body,cache_dir=OUT)
        try:
            action,missing,final = v.review(response,items)
        except (ValueError,TypeError,KeyError):
            action,missing,final = "invalid",None,None
        try:
            correct = base.grade(final,keys,case["gold"],chunks)["strict"]
        except (ValueError,TypeError,KeyError,AttributeError):
            correct = False
        return dict(variant=name,run=attempt,action=action,missing=missing,empty=final==[],
                    success=(correct and not missing if name=="relevant_six" else missing is True and final==[]),
                    retained=final==items,tokens=response["prompt"]+response["completion"])
    jobs = [(k,i) for i in range(REPEATS) for k in versions]
    if live:
        async with httpx.AsyncClient(base_url="https://api.deepseek.com",timeout=120,
                headers={"Authorization":"Bearer "+os.environ["OPENAI_API_KEY"]}) as client:
            rows = await asyncio.gather(*(probe(client,*j) for j in jobs))
    else:
        rows = [await probe(None,*j) for j in jobs]
    summary = {k:{metric:sum(r[metric] for r in rows if r["variant"]==k)
                  for metric in ("success","retained","empty")} for k in versions}
    report = dict(case=CASE,model=base.MODEL,repeats=REPEATS,retrieval=retrieval,
                  tokens=sum(r["tokens"] for r in rows),summary=summary,rows=rows)
    (OUT/"metrics.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
    print(summary,report["tokens"])


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live",action="store_true")
    asyncio.run(run(parser.parse_args().live))
