"""固定 100 段候选的五路规格问答实验。默认只读本地缓存，--live 才会产生模型费用。"""
import argparse
import asyncio
from collections import Counter
from decimal import Decimal
from hashlib import sha256
import json
import math
import os
from pathlib import Path
from statistics import mean, median
from time import perf_counter

import httpx

from eval_candidate_scale import OUT as INPUT, ROOT, expanded_sources
from catalog import LABELS, LEVEL, PLATFORM

OUT = ROOT / ".tools/raglab/answer-e2e"
OUT_V2 = OUT.with_name("answer-e2e-v2")
MODEL = "deepseek-flash"
ARMS = "ABCDE"
SYSTEM = {
    "answer": """你是中文商品配置顾问，直接用规格清单回答问题。输入各行依次为编号、产品、平台、档位、参数、公布值，以 | 分隔。只依据本次资料，严格匹配产品、平台、最低或推荐档位。“最低及推荐”同时适用两档。按问题顺序每个诉求给一项，参数和公布值逐字完整照抄，不做翻译或换算，标注对应整数编号。缺少依据的项省略，全缺则 items 为空数组。只返回 JSON，格式 {"items":[{"field":"参数","value":"公布值","ref":1}]}。""",
    "rank": """请对以下产品资料做相关性重排，优先覆盖问题的每个诉求，严格区分产品、平台、最低或推荐档位。“最低及推荐”同时适用两档。按相关性从高到低选出恰好六条，返回六个互不重复的整数编号。只返回 JSON，格式 {"ids":[1,2,3,4,5,6]}。""",
    "select": """选出能直接回答问题的最少证据，覆盖不同诉求，严格区分产品、平台、最低或推荐档位。“最低及推荐”同时适用两档。一个诉求最多一段，缺少依据时不选该项。返回零到两个互不重复的整数编号。只返回 JSON，格式 {"ids":[1]}。""",
}


def digest(s):
    return sha256(s.encode()).hexdigest()


def dataset(n):
    """固定分层抽样，只按来源和诉求数量分层，抽题时不看各策略的表现。"""
    ranks = INPUT / "ranks.jsonl"
    manifest = json.loads((ROOT/"docs/experiments/candidate-scale/metrics.json").read_text())
    if sha256(ranks.read_bytes()).hexdigest() != manifest["ranks_sha256"]:
        raise ValueError("候选文件与归档不符，请先复核 eval_candidate_scale.py 结果")
    chunks = {}
    original, extra = expanded_sources()
    for src in original + extra:
        for name, value in src["specs"].items():
            parts = name.split(".")
            system, tier = (PLATFORM[parts[0]], LEVEL[parts[1]]) if len(parts)==3 else ("","")
            chunks[src["id"]+"."+name] = [src["product"], system, tier, LABELS[parts[-1]], value]
    if {k:" ".join(v) for k,v in chunks.items()} != json.loads((INPUT/"chunks.json").read_text()):
        raise ValueError("片段发生变化")
    with ranks.open() as stream:
        rows = [r for r in map(json.loads, stream) if r["condition"] == 100]
    rows.sort(key=lambda r:digest("salegent-e2e-v1/"+r["id"]))
    strata = [[r for r in rows if r["group"]==g and len(r["gold"])==count]
              for g,count in (("original",1),("extra",2),("original",2),("extra",1))]
    sample = [r for group in zip(*strata) for r in group][:n]
    if len(sample)!=n:
        raise ValueError("样本不足")
    return chunks, sample


def payload(stage, question, keys, chunks, *, legacy=False):
    lines = [" | ".join([str(i), *chunks[key]]) for i,key in enumerate(keys,1)]
    docs = "\n".join(lines) if legacy else (
        f"资料数量：{len(lines)}\n可用资料：" + json.dumps(lines,ensure_ascii=False))
    return dict(model=MODEL, temperature=0, max_tokens=512 if stage=="answer" else 96,
                thinking={"type":"disabled"}, response_format={"type":"json_object"},
                messages=[{"role":"system","content":SYSTEM[stage]},
                          {"role":"user","content":question+"\n"+docs}])


def valid_refs(ids, n):
    return (isinstance(ids,list) and all(type(i) is int and 1<=i<=n for i in ids)
            and len(ids)==len(set(ids)))


def selected(stage, data, keys):
    ids = data.get("ids")
    if not valid_refs(ids,len(keys)) or (len(ids)!=6 if stage=="rank" else len(ids)>2):
        raise ValueError("选证编号无效")
    return [keys[i-1] for i in ids]


def normalize(text):
    return " ".join(text.split())


def grade(items, keys, gold, chunks):
    """分开核对答案字段值、引用来源、引用与答案的对应关系。只忽略空白差异。"""
    if not isinstance(items,list) or not valid_refs([x["ref"] for x in items],len(keys)):
        raise ValueError("引用编号无效")
    refs = [keys[x["ref"]-1] for x in items]
    def facts(k):
        return tuple(map(normalize,chunks[k][-2:]))
    given = [(normalize(x["field"]),normalize(x["value"])) for x in items]
    expected = [facts(k) for k in gold]
    supported = sum(a==facts(k) for a,k in zip(given,refs))
    correct = Counter(given)==Counter(expected)
    cited = set(refs)==set(gold)
    return dict(correct=correct,cited=cited,strict=correct and cited and supported==len(items),
                coverage=sum((Counter(given)&Counter(expected)).values())/len(gold),
                supported=supported,claims=len(items),refs=refs,
                grounded=sum(k in gold and a==facts(k) for a,k in zip(given,refs)))


async def balance(client):
    try:
        res = await client.get("/user/balance")
        return next(Decimal(i["total_balance"]) for i in res.json()["balance_infos"]
                    if i["currency"]=="CNY")
    except (httpx.HTTPError, KeyError, ValueError, StopIteration):
        return None


async def request(client, uid, stage, body, *, cache_dir=OUT):
    """逐调用缓存。相同输入在不同实验组中单独执行，断点续跑才读缓存。"""
    fingerprint = digest(json.dumps(body,sort_keys=True,ensure_ascii=False))
    path = cache_dir/f"{uid}-{stage}.json"
    if path.exists():
        cached = json.loads(path.read_text())
        if cached["fingerprint"]!=fingerprint:
            raise RuntimeError(f"{uid} 输入变化，请用不同的输出目录")
        return cached
    if client is None:
        raise RuntimeError(f"缺少缓存 {uid}，需显式 --live")
    start = perf_counter()
    res = await client.post("/chat/completions",json=body)
    ms = round((perf_counter()-start)*1000,1)
    res.raise_for_status()
    obj = res.json()
    choice, usage = obj["choices"][0], obj["usage"]
    if obj["model"] != MODEL:
        raise RuntimeError("返回的模型与实验配置不一致")
    record = dict(fingerprint=fingerprint,stage=stage,ms=ms,model=obj["model"],
                  prompt=usage["prompt_tokens"],completion=usage["completion_tokens"],
                  cached=usage.get("prompt_cache_hit_tokens"),finish=choice["finish_reason"],
                  text=choice["message"]["content"])
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(record,ensure_ascii=False))
    tmp.replace(path)
    return record


async def trial(client, r, arm, chunks, *, legacy=False):
    uid = r["id"]+"-"+arm
    keys = r["pool"] if arm in "AD" else r["methods"]["rrf" if arm=="B" else "topic"]["top"]
    calls = []

    async def ask(stage):
        body = payload(stage,r["question"],keys,chunks,legacy=legacy)
        response = await request(client,uid,stage,body,cache_dir=OUT if legacy else OUT_V2)
        calls.append(response)
        data = json.loads(response["text"] or "null")
        if response["finish"]!="stop" or not isinstance(data,dict):
            raise ValueError("格式错误")
        return data

    invalid = False
    items = None
    try:
        if arm in "DE":
            stage = "rank" if arm=="D" else "select"
            keys = selected(stage, await ask(stage), keys)
        items = (await ask("answer")).get("items")
        scores = grade(items, keys, r["gold"], chunks)
    except (KeyError,AttributeError,TypeError,ValueError):
        if not calls:
            raise
        invalid = True
        scores = grade([],keys,r["gold"],chunks)
    if invalid and isinstance(items,list):
        scores["claims"] = len(items)
    return dict(id=r["id"],arm=arm,invalid=invalid,gold=r["gold"],available=calls[-1]["stage"]=="answer" and set(r["gold"])<=set(keys),
                prompt=sum(c["prompt"] for c in calls),completion=sum(c["completion"] for c in calls),
                calls=len(calls),ms=round(sum(c["ms"] for c in calls),1),
                tokens=sum(c["prompt"]+c["completion"] for c in calls),**scores)


def summary(rows):
    out = {}
    for arm in ARMS:
        batch = [r for r in rows if r["arm"]==arm]
        n = len(batch)
        times = sorted(r["ms"] for r in batch)
        out[arm] = dict(n=n,**{k:sum(r[k] for r in batch) for k in
                               ("strict","correct","cited","available","invalid","claims","supported","grounded","calls","prompt","completion","tokens")},
                        mean_tokens=round(mean(r["tokens"] for r in batch),1),
                        mean_coverage=round(mean(r["coverage"] for r in batch),4),
                        p50_ms=round(median(times),1),p95_ms=times[math.ceil(n*.95)-1])
    return out


def analyze(cases, rows):
    """配对统计同一题上的得失，单独列出证据缺失与生成阶段失败。"""
    by_id = {(r["id"],r["arm"]):r for r in rows}
    if len(rows)!=len(cases)*len(ARMS) or len(by_id)!=len(rows):
        raise ValueError("题目未全部配对")
    pairs = {}
    for left,right in ("AD","BC","CE","AC","CD"):
        delta = {"gained":[],"lost":[]}
        for case in cases:
            uid = case["id"]
            a,b = (by_id[uid,arm]["strict"] for arm in (left,right))
            if a!=b:
                delta["gained" if b else "lost"].append(uid)
        pairs[left+"->"+right] = delta
    results = summary(rows)
    for arm in ARMS:
        for size in (1,2):
            results[arm][f"strict_{size}"] = sum(by_id[c["id"],arm]["strict"]
                                                 for c in cases if len(c["gold"])==size)
    return dict(model=MODEL,questions=len(cases),summary=results,pairs=pairs,rows=rows)


async def run(n, live, workers, legacy=False):
    chunks, cases = dataset(n)
    dest = OUT if legacy else OUT_V2
    dest.mkdir(exist_ok=True,parents=True)
    gate = asyncio.Semaphore(workers)
    rows = []
    missing = []
    async def job(r,arm):
        async with gate:
            try:
                rows.append(await trial(client,r,arm,chunks,legacy=legacy))
            except (httpx.TransportError,httpx.HTTPStatusError) as exc:
                status = getattr(getattr(exc,"response",None),"status_code",None)
                if status is not None and status not in (429,500,502,503,504):
                    raise
                missing.append((r["id"],arm))
                print("待补测",r["id"],arm,type(exc).__name__,status,flush=True)
                if len(missing)>=12:
                    raise RuntimeError("累计多次请求异常，中止实验")
                return
            if len(rows)%20==0:
                print(len(rows),"/",n*5,flush=True)

    async def execute():
        await asyncio.gather(*(job(r,a) for r in cases for a in sorted(ARMS,key=lambda a:digest(r["id"]+a))))

    client = None
    if live:
        async with httpx.AsyncClient(base_url="https://api.deepseek.com", timeout=180,
                headers={"Authorization":"Bearer "+os.environ["OPENAI_API_KEY"]}) as client:
            before = await balance(client)
            try:
                await execute()
            finally:
                after = await balance(client)
                if before is not None and after is not None:
                    print("窗口余额变化 CNY",before-after,flush=True)
    else:
        await execute()
    if missing:
        raise RuntimeError(f"本轮有未完成请求，请复用缓存补测 {missing}")
    rows.sort(key=lambda r:(r["id"],r["arm"]))
    report = analyze(cases,rows)
    (dest/f"result-{n}.json").write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n")
    print(json.dumps(report["summary"],ensure_ascii=False))


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live",action="store_true")
    parser.add_argument("--n",type=int,choices=[2,4,12,24,48,96],default=48)
    parser.add_argument("--workers",type=int,choices=range(1,21),default=4)
    parser.add_argument("--legacy",action="store_true",help="重放 58 号实验的历史输入格式")
    args = parser.parse_args()
    asyncio.run(run(args.n,args.live,args.workers,args.legacy))
