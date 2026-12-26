"""独立正控。每题在 D 组已答对的六段资料上人为注入一处错误，验证器不可见标签。"""
import argparse
import asyncio
import json
import os
from collections import Counter
from copy import deepcopy

import httpx
import eval_answer_verify as v
from eval_answer_e2e import digest, grade, request

OUT = v.OUT / "faults"
KINDS = ("scope","omission","ref","value")


def alternatives(items, keys, chunks):
    """优先用同名参数的其他平台、档位或产品值，保持错误引文本身有出处。"""
    used = {item["ref"] for item in items}
    return [(i,j) for i,item in enumerate(items) for j,k in enumerate(keys,1)
            if j not in used and chunks[k][-2]==item["field"] and chunks[k][-1]!=item["value"]]


def corrupt(kind, items, keys, chunks):
    copy = deepcopy(items)
    if kind=="scope":
        i,j = alternatives(items,keys,chunks)[0]
        copy[i].update(ref=j,value=chunks[keys[j-1]][-1])
    elif kind=="omission":
        if len(items)!=2:
            raise ValueError("缺少第二个字段")
        copy.pop()
    elif kind=="ref":
        copy[0]["ref"] = len(keys)+1
    elif kind=="value":
        i,j = alternatives(items,keys,chunks)[0]
        copy[i]["value"] = chunks[keys[j-1]][-1]
    else:
        raise ValueError(kind)
    return copy


def fixtures(chunks, jobs):
    pool = sorted([job for job in jobs if job[-1]["arm"]=="D"],key=lambda j:digest("positive/"+j[0]))
    chosen = []
    # 先分配条件更严格的两组，给双字段漏答组至少保留 12 题。
    for kind in ("scope","value","omission","ref"):
        count = 0
        for job in list(pool):
            uid,body,keys,original,old = job
            if not old["strict"] or len(keys)!=6:
                raise ValueError(uid)
            if kind in ("scope","value"):
                if not alternatives(original,keys,chunks):
                    continue
                if len(original)==2 and sum(len(j[3])==2 for j in pool)<=12:
                    continue
            if kind=="omission" and len(original)!=2:
                continue
            broken = corrupt(kind,original,keys,chunks)
            if kind!="ref" and grade(broken,keys,old["gold"],chunks)["strict"]:
                raise ValueError("错误未生效")
            altered = deepcopy(body)
            content = body["messages"][1]["content"].rsplit("\n待核实答复\n",1)[0]
            altered["messages"][1]["content"] = content+"\n待核实答复\n"+json.dumps(
                {"items":broken},ensure_ascii=False,separators=(",",":"))
            chosen.append((uid,kind,altered,keys,broken,old))
            pool.remove(job)
            count+=1
            if count==12:
                break
        if count!=12:
            raise ValueError(f"样本分配不足 {kind} {count}")
    return sorted(chosen,key=lambda job:digest("order/"+job[0]))


async def run(live):
    chunks, jobs = await v.prepare(legacy=True)
    cases = fixtures(chunks,jobs)
    OUT.mkdir(parents=True,exist_ok=True)
    gate = asyncio.Semaphore(8)
    async def check(client, case):
        uid,kind,body,keys,broken,old = case
        async with gate:
            reply = await request(client,uid,"verify",body,cache_dir=OUT)
        row = v.evaluate(reply,broken,keys,{**old,"strict":False,
                         "claims":len(broken),"grounded":len(broken)-int(kind!="omission")},chunks)
        return {k:row[k] for k in ("id","after","action","invalid","tokens","missing","ms","refs")} | {"kind":kind}
    if live:
        async with httpx.AsyncClient(base_url="https://api.deepseek.com",timeout=180,
               headers={"Authorization":"Bearer "+os.environ["OPENAI_API_KEY"]}) as client:
            rows = await asyncio.gather(*(check(client,c) for c in cases))
    else:
        rows = [await check(None,c) for c in cases]
    report = dict(model=v.base.MODEL,prompt_sha256=digest(v.LEGACY_VERIFY),n=len(rows),
                  counts=Counter(r["kind"] for r in rows),
                  corrected=Counter(r["kind"] for r in rows if r["after"]),
                  tokens=sum(r["tokens"] for r in rows),rows=rows)
    (OUT/"metrics.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
    print(report["corrected"],report["tokens"])


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live",action="store_true")
    asyncio.run(run(parser.parse_args().live))
