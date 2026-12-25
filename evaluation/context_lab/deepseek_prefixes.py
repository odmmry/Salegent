"""仅 --live 访问 DeepSeek，默认检查本地缓存。原文和分块提示词与首轮一致。"""
import argparse
import asyncio
from decimal import Decimal
import json
import os
from time import perf_counter

import httpx

from prefixes import OUT, corpus, digest, prompts

DEST = OUT.parent / "context-deepseek"
MODEL = "deepseek-flash"
API = "https://api.deepseek.com"
LIMIT = 88


async def balance(client):
    """仅读取余额计算差值，不保存或打印账户余额。"""
    try:
        res = await client.get('/user/balance')
        res.raise_for_status()
        return next(Decimal(r['total_balance']) for r in res.json()['balance_infos']
                    if r['currency']=='CNY')
    except (httpx.HTTPError, KeyError, ValueError, StopIteration):
        return None


async def generate(client, pid, prompt):
    payload = dict(model=MODEL, messages=[dict(role='user', content=prompt)], temperature=0,
                   max_tokens=LIMIT, stream=False, thinking=dict(type='disabled'))
    for attempt in range(4):
        try:
            res = await client.post('/chat/completions',json=payload)
        except httpx.TransportError:
            if attempt==3:
                raise
        else:
            if res.status_code==200:
                break
            if res.status_code not in (429,500,502,503,504) or attempt==3:
                raise RuntimeError(f'{pid} HTTP {res.status_code}')
        await asyncio.sleep(2**attempt)
    data = res.json()
    if data['model'] != MODEL:
        raise ValueError('服务端模型与实验配置不符')
    choice = data['choices'][0]
    usage = data['usage']
    text = (choice['message']['content'] or '').strip()
    if choice['finish_reason']=='length':
        text = ''
    elif not text or choice['finish_reason']!='stop':
        raise ValueError(f'{pid} 无有效回复')
    return dict(id=pid, prompt_sha256=digest(prompt), prefix=text, model=data['model'],
                input=usage['prompt_tokens'], output=usage['completion_tokens'],
                cached=usage.get('prompt_cache_hit_tokens'), attempts=attempt+1,
                finish=choice['finish_reason'])


def jobs_for(path):
    rows, _, parts = corpus()
    jobs = dict(prompts(rows,parts))
    if len(jobs)!=710:
        raise ValueError('候选范围已经变化，请重新确认实验规模')
    return missing(path,jobs)


def missing(path,jobs):
    jobs = dict(jobs)
    if path.exists():
        for line in path.read_text().splitlines():
            r = json.loads(line)
            if r['model']!=MODEL or r['prompt_sha256']!=digest(jobs.pop(r['id'])):
                raise ValueError('历史结果与当前请求不匹配')
    return list(jobs.items())


async def run(live):
    path = DEST/'prefixes.jsonl'
    await run_batch(live,DEST,jobs_for(path))


async def run_batch(live,dest,jobs):
    path = dest/'prefixes.jsonl'
    print('pending',len(jobs),flush=True)
    if not live or not jobs:
        return
    if os.environ.get('OPENAI_MODEL_ID')!=MODEL or os.environ['OPENAI_BASE_URL'].rstrip('/') not in (API,API+'/v1'):
        raise ValueError('本实验要求项目配置为 DeepSeek Flash 官方接口')
    dest.mkdir(exist_ok=True,parents=True)
    headers = {'Authorization':'Bearer '+os.environ['OPENAI_API_KEY']}
    async with httpx.AsyncClient(base_url=API,headers=headers,timeout=60,follow_redirects=False) as client:
        before = await balance(client)
        start = perf_counter()
        done = 0
        with path.open('a') as f:
            async def save(job):
                nonlocal done
                row = await generate(client,*job)
                print(json.dumps(row,ensure_ascii=False),file=f,flush=True)
                done+=1
                if done==1 or done%50==0 or done==len(jobs):
                    print(done,round(perf_counter()-start,1),row['model'],flush=True)
            # 首条先验证模型与格式。每条完成立即落盘，某批出错后停发新请求。
            try:
                await save(jobs[0])
                for i in range(1,len(jobs),12):
                    results = await asyncio.gather(*(save(j) for j in jobs[i:i+12]),return_exceptions=True)
                    for result in results:
                        if isinstance(result,Exception):
                            raise result
            finally:
                elapsed = round(perf_counter()-start,2)
                await asyncio.sleep(3)
                after = await balance(client)
                delta = str(before-after) if before is not None and after is not None else None
                summary = dict(model=MODEL,completed=done,elapsed_sec=elapsed,balance_delta_cny=delta)
                with (dest/'runs.jsonl').open('a') as log:
                    print(json.dumps(summary),file=log)
                print(summary,flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--live', action='store_true',help='请求付费 DeepSeek API，仅补齐缺失的前缀')
    asyncio.run(run(parser.parse_args().live))
