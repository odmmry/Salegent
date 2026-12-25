"""同一批文章先改变输入格式再重新分块。模型只能接触变换后的文档和片段。"""
import argparse
import asyncio
import json
from datetime import date, timedelta

import benchmark as bench
from deepseek_prefixes import DEST, missing, run_batch
from prefixes import corpus, digest, kc, prompts
from app.knowledge.service_docs import ServiceDraft, service_blocks, index_text

HERE = DEST.parent/'context-format'
STYLES = ('markdown','plain','detached','missing')
ARTICLES = {'soft-code','soft-docker-win','soft-docker-linux','soft-docker-mac','soft-sketchup','soft-studio'}


def rewrite(style, heading, value):
    if style=='plain':
        return f'{heading}：{value}'
    if style=='detached':
        return f'{heading}\n\n{value}'
    if style=='missing':
        return value
    raise ValueError(style)


def transform(rows, parts, current, style):
    """以原始值定位计分目标，独立标题也参与检索，但只命中标题不得分。"""
    docs, chunks, indexes = rows.copy(), parts.copy(), current.copy()
    if style=='markdown':
        return docs, chunks, indexes
    for key in sorted(ARTICLES):
        row = rows[key]
        assert row['kind']=='article' and row['metadata']['origin']=='official'
        fields = [(i,h,v) for i,(k,h,v) in parts.items() if k==key]
        body = '\n\n'.join(rewrite(style,h,v) for _,h,v in fields)
        docs[key] = dict(row,body=body)
        draft = ServiceDraft(key=key,kind='article',topic=row['topic'],title=row['title'],
                             body=body,reviewed=str(date.today()),expires=str(date.today()+timedelta(days=1)))
        draft.check()
        blocks = iter(service_blocks(draft))
        for pid,h,v in fields:
            if style=='detached':
                label,text = next(blocks)
                assert text==h
                label_id = pid+'-label'
                chunks[label_id] = key,label,text
                indexes[label_id] = index_text(draft,label,text)
            label,text = next(blocks)
            assert label==draft.title and text.endswith(v)
            chunks[pid] = key,label,text
            indexes[pid] = index_text(draft,label,text)
        assert next(blocks,None) is None
    return docs,chunks,indexes


def inputs():
    rows, current, parts = corpus()
    packs = {s:transform(rows,parts,current,s) for s in STYLES}
    jobs = {}
    for style,(docs,chunks,_) in packs.items():
        if style=='markdown':
            continue
        affected = {i:item for i,item in chunks.items() if item[0] in ARTICLES}
        for pid,prompt in prompts(docs,affected):
            jobs[style+'/'+pid] = prompt
    if len(jobs)!=164:
        raise ValueError('评测语料规模改变，请先复核')
    return packs,jobs


def evaluate(packs,jobs):
    path = HERE/'prefixes.jsonl'
    if missing(path,jobs):
        raise ValueError('请先补齐前缀')
    generated = {r['id']:r for r in map(json.loads,path.read_text().splitlines())}
    old_docs, old_parts, _ = packs['markdown']
    previous = bench.read_prefixes(old_docs,old_parts,DEST)
    summary = dict(usage={k:sum(x[k] for x in generated.values()) for k in ('input','output','attempts')},
                   styles={})
    results = []
    for style,(docs,chunks,current) in packs.items():
        tech = {i:p for i,p in chunks.items() if bench.scope(docs[p[0]])=='technical'}
        px = {i:(generated[style+'/'+i] if style!='markdown' and p[0] in ARTICLES else previous[i])
              for i,p in tech.items()}
        variants = bench.variants(docs,tech,current,px)
        indexes = {arm:variants[arm] for arm in 'CDEP'}
        questions = [q for q in bench.questions(docs,chunks) if q['category']=='tool']
        pools = {'technical':sorted(tech,key=digest)}
        prepared,_ = bench.prepare(indexes,pools)
        bench.evaluate(questions,pools,prepared,docs)
        summary['styles'][style] = dict(chunks=len(tech),arms={a:bench.metrics(questions,a) for a in indexes},
                                       ec=bench.contrast(questions,'E','C'))
        for q in questions:
            results.append(dict(style=style,**q,targets=[
                dict(heading=tech[g][1],value=tech[g][2],prefix=px[g]['prefix']) for g in q['gold']]))
    (HERE/'format.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n')
    (HERE/'rankings.jsonl').write_text(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in results))


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--live',action='store_true',help='通过付费接口补齐缺失的变体说明')
    args = parser.parse_args()
    packs,jobs = inputs()
    if args.live:
        asyncio.run(run_batch(True,HERE,missing(HERE/'prefixes.jsonl',jobs)))
    evaluate(packs,jobs)
