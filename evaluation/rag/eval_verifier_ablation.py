"""固定问题、资料与待核实答复，2×2 比较显式空列表和独立核查指令。"""
import argparse
import asyncio
import json
import os

import httpx

import eval_answer_verify as v
from eval_verify_faults import alternatives, corrupt

base = v.base
OUT = v.OUT.with_name("verifier-ablation")
ARMS = {"legacy":(False,False), "count":(True,False),
        "prompt":(False,True), "both":(True,True)}
CASE = "s289070-1"


def variants(question, keys, chunks, answer):
    return {arm:v.verification_payload(question,keys,chunks,answer,
                                         explicit=explicit,independent=independent)
            for arm,(explicit,independent) in ARMS.items()}


async def inputs():
    """原个案重复与跨题控制分开。每道控制题包含空集、正确回答和适用范围错误三个条件。"""
    chunks,jobs = await v.prepare(legacy=True)
    _,cases = base.dataset(48)
    questions = {r["id"]:r["question"] for r in cases}
    eligible = []
    fixtures = []
    for uid,body,keys,original,old in jobs:
        if uid==CASE+"-E":
            if keys or not old["invalid"]:
                raise ValueError("空证据个案发生变化")
            fixtures.extend((f"replay-{i}","replay",old,[],original) for i in range(5))
        if uid.endswith("-D") and old["id"]!=CASE and old["strict"] and alternatives(original,keys,chunks):
            eligible.append((old,keys,original))
    for old,keys,original in sorted(eligible,key=lambda j:base.digest("ablation/"+j[0]["id"]))[:12]:
        uid = old["id"]
        fixtures.extend([(uid+"-empty","empty",old,[],original),
                         (uid+"-clean","clean",old,keys,original),
                         (uid+"-scope","scope",old,keys,corrupt("scope",original,keys,chunks))])
    if len(fixtures)!=41:
        raise ValueError("样本数量异常")
    requests = []
    for uid,kind,old,keys,items in fixtures:
        answer = json.dumps({"items":items},ensure_ascii=False,separators=(",",":"))
        if kind=="replay":
            answer = json.loads((base.OUT/f"{CASE}-E-answer.json").read_text())["text"]
        arms = variants(questions[old["id"]],keys,chunks,answer)
        if kind=="replay":
            await base.request(None,CASE+"-E","verify",arms["legacy"],cache_dir=v.OUT)
        for arm,body in arms.items():
            requests.append((uid+"-"+arm,kind,arm,body,items,keys,old))
    return chunks,sorted(requests,key=lambda x:base.digest(x[0]))


def score(reply,items,keys,gold,chunks):
    try:
        action,missing,final = v.review(reply,items)
        if not keys:
            return action=="revise" and missing and final==[]
        return not missing and base.grade(final,keys,gold,chunks)["strict"]
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


async def run(live):
    chunks,jobs = await inputs()
    OUT.mkdir(parents=True,exist_ok=True)
    gate = asyncio.Semaphore(8)

    async def check(client,job):
        uid,kind,arm,body,items,keys,old = job
        async with gate:
            reply = await base.request(client,uid,"verify",body,cache_dir=OUT)
        return dict(id=old["id"],condition=kind,arm=arm,request=uid,
                    passed=score(reply,items,keys,old["gold"],chunks),
                    tokens=reply["prompt"]+reply["completion"],ms=reply["ms"])

    if live:
        async with httpx.AsyncClient(base_url="https://api.deepseek.com",timeout=180,
                headers={"Authorization":"Bearer "+os.environ["OPENAI_API_KEY"]}) as client:
            rows = await asyncio.gather(*(check(client,j) for j in jobs))
    else:
        rows = [await check(None,j) for j in jobs]
    summary = {a:{k:sum(r["passed"] for r in rows if r["arm"]==a and r["condition"]==k)
                  for k in ("replay","empty","clean","scope")} for a in ARMS}
    report = dict(model=base.MODEL,summary=summary,tokens=sum(r["tokens"] for r in rows),
                  prompt_sha256=base.digest(v.VERIFY),rows=rows)
    (OUT/"metrics.json").write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n")
    print(summary,report["tokens"])


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live",action="store_true")
    asyncio.run(run(parser.parse_args().live))
