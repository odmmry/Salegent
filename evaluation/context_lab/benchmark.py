"""对照索引内容，其他条件不变。默认回放已生成的前缀，全程不连接模型服务。"""
from collections import Counter, defaultdict
from pathlib import Path
from time import perf_counter_ns
import argparse
import json
import math
import random
import statistics

from prefixes import OUT, ROOT, corpus, digest, kc, prompts
from app.knowledge.service_docs import TOPICS
from deepseek_prefixes import DEST, MODEL

QUESTIONS = Path(__file__).with_name('questions.tsv')
RUNS = 3
kc.CACHE = ROOT/'.tools/context-lab'


def scope(row):
    if row['kind'] in {'faq','policy'}:
        return 'public'
    if row['kind']=='case':
        return 'staff_cases'
    return 'technical'


def target(pid, rows):
    """规则与案例可以回读整篇。技术参数必须定位到具体一行才记分。"""
    doc = pid.split(':')[0]
    return pid if rows[doc]['kind'] in {'table','article'} else doc


def questions(rows, parts):
    valid = {target(pid,rows) for pid in parts}
    seen = set()
    for line in QUESTIONS.read_text().splitlines():
        keys,q = line.split('\t')
        gold = keys.split(',')
        if not q or q in seen or len(set(gold))!=len(gold) or not set(gold)<=valid:
            raise ValueError(line)
        seen.add(q)
        docs = [rows[g.split(':')[0]] for g in gold]
        if len({d['category'] for d in docs})!=1:
            raise ValueError(line)
        yield dict(q=q, gold=gold, category=docs[0]['category'], pool=scope(docs[0]))


def read_prefixes(rows, parts, out=OUT):
    records = [json.loads(x) for x in (out/'prefixes.jsonl').read_text().splitlines()]
    by_id = {r['id']:r for r in records}
    if len(records)!=len(parts) or by_id.keys()!=parts.keys():
        raise ValueError('前缀不全或有重复')
    for pid,prompt in prompts(rows,parts):
        r = by_id[pid]
        if out==DEST and (r.get('model')!=MODEL or r.get('finish')!=('stop' if r['prefix'] else 'length')):
            raise ValueError(f'{pid} 非预期的 DeepSeek 记录')
        if digest(prompt)!=r['prompt_sha256'] or (not r['prefix'].strip() and r['output']!=88):
            raise ValueError(pid)
    return by_id


def variants(rows, parts, current, prefixes):
    """P 额外保留项目原有的 FAQ 只索引问题、其他类型索引标题和段名的方案。"""
    indexes = defaultdict(dict)
    for pid,(key,heading,value) in parts.items():
        row = rows[key]
        title = row['title']
        meta = ' '.join(dict.fromkeys([title,kc.LABELS[row['category']],TOPICS[row['topic']],heading]))
        indexes['A'][pid] = value
        indexes['B'][pid] = title+' '+value
        indexes['C'][pid] = meta+' '+value
        if prefixes:
            prefix = prefixes[pid]['prefix']
            indexes['D'][pid] = (prefix+' ' if prefix else '')+value
            indexes['E'][pid] = meta+' '+(prefix+' ' if prefix else '')+value
        indexes['P'][pid] = current[pid]
    return indexes


def prepare(indexes, pools):
    model = kc.retrieval.encoder()
    if model is None:
        raise RuntimeError('请先准备本地 BGE 模型')
    prepared, cost = {}, {}
    for arm,texts in indexes.items():
        counts = {k:Counter(kc.retrieval.terms(t)) for k,t in texts.items()}
        lengths = [len(model.tokenizer.encode(t).ids) for t in texts.values()]
        # local_vectors 会拒绝超窗文本，避免不同组因静默截断而丢失正文。
        vectors = kc.local_vectors(texts,model)
        cost[arm] = dict(index_tokens=sum(lengths),max_length=max(lengths))
        prepared[arm] = {pool:kc.Supplement({}, {}, {}, {i:counts[i] for i in ids},
                            {i:vectors[i] for i in ids}, ()) for pool,ids in pools.items()}
        print(arm, cost[arm],flush=True)
    return prepared,cost


def measure(q, ids, index, rows):
    start = perf_counter_ns()
    ranks = kc.retrieval.rank_candidates(q['q'],ids,index)
    if len(ranks['dense'])!=len(ids):
        raise RuntimeError('语义检索失败')
    order = list(dict.fromkeys(target(pid,rows) for pid in ranks['hybrid']))
    ms = (perf_counter_ns()-start)/1e6
    gold = q['gold']
    positions = [order.index(g)+1 for g in gold]
    return dict(top5=order[:5], ranks=positions),ms


def evaluate(qs, pools, prepared, rows):
    """轮换每道题的起始组，计时包括实时查询编码与去重，排除预热和建库。"""
    arms = list(prepared)
    latencies = defaultdict(list)
    for pool,ids in pools.items():
        q = next(q for q in qs if q['pool']==pool)
        for arm in arms:
            measure(q,ids,prepared[arm][pool],rows)
    for r in range(RUNS):
        for j,q in enumerate(qs):
            pool = q['pool']
            shift = (j+r)%len(arms)
            for arm in arms[shift:]+arms[:shift]:
                result,ms = measure(q,pools[pool],prepared[arm][pool],rows)
                if r and q['results'][arm]!=result:
                    raise ValueError('回放排名变化')
                q.setdefault('results',{})[arm] = result
                latencies[arm].append(ms)
        print('pass',r+1,flush=True)
    return latencies


def recall(q, arm):
    ranks = q['results'][arm]['ranks']
    return sum(v<=5 for v in ranks)/len(ranks)


def metrics(qs, arm):
    first = [min(q['results'][arm]['ranks']) for q in qs]
    hits = [recall(q,arm) for q in qs]
    return dict(n=len(qs),recall5=round(statistics.mean(hits),6),
                mrr=round(statistics.mean(1/r for r in first),6),
                top1=first.count(1),complete5=hits.count(1))


def contrast(qs,x,y):
    """配对差值。按首个目标文档聚类重采样，区间仅反映这份题集的不确定性。"""
    groups = defaultdict(list)
    delta = [recall(q,x)-recall(q,y) for q in qs]
    for q,d in zip(qs,delta):
        groups[q['gold'][0].split(':')[0]].append(d)
    rng = random.Random(42)
    clusters = list(groups.values())
    samples = sorted(sum(map(sum,s))/sum(map(len,s)) for s in
                     (rng.choices(clusters,k=len(clusters)) for _ in range(3000)))
    return dict(delta=round(statistics.mean(delta),6),win=sum(d>0 for d in delta),
                loss=sum(d<0 for d in delta),tie=delta.count(0),
                interval95=[round(samples[i],6) for i in (75,2924)])


def main(full=False, deepseek=False):
    out = DEST if deepseek else OUT
    out.mkdir(parents=True,exist_ok=True)
    rows,current,parts = kc.read() if full else corpus()
    qs = list(questions(rows,parts))
    prefixes = {} if full else read_prefixes(rows,parts,out)
    indexes = variants(rows,parts,current,prefixes)
    pools = defaultdict(list)
    for pid in sorted(parts,key=digest):
        pools[scope(rows[parts[pid][0]])].append(pid)
    prepared,cost = prepare(indexes,pools)
    latencies = evaluate(qs,pools,prepared,rows)
    stats = dict(documents=len(rows),chunks=len(parts),pools={k:len(v) for k,v in pools.items()},
                 questions_sha256=digest(QUESTIONS.read_text()),repetitions=RUNS,
                 bge=kc.signature(),arms={},comparisons={})
    if prefixes:
        stats['generation'] = {k:sum(p[k] for p in prefixes.values()) for k in ['input','output']}
        stats['generation']['truncated'] = sum(not p['prefix'] for p in prefixes.values())
        if deepseek:
            gen = stats['generation']
            gen['model'] = MODEL
            gen['attempts'] = sum(p['attempts'] for p in prefixes.values())
            if all(isinstance(p.get('cached'),int) for p in prefixes.values()):
                gen['cached_input'] = sum(p['cached'] for p in prefixes.values())
    groups = {c:[q for q in qs if q['category']==c] for c in sorted({q['category'] for q in qs})}
    groups['multi'] = [q for q in qs if len(q['gold'])>1]
    groups['technical'] = [q for q in qs if q['pool']=='technical']
    for arm in indexes:
        times = sorted(latencies[arm])
        s = dict(**metrics(qs,arm),**cost[arm],p50_ms=round(statistics.median(times),3),
                 p95_ms=round(times[math.ceil(len(times)*.95)-1],3))
        print(arm,s,flush=True)
        stats['arms'][arm] = dict(**s,groups={k:metrics(v,arm) for k,v in groups.items()})
    for x,y in ['BA','CB','CP','EB','DB','EC','EP','DP','DC','ED']:
        if x in indexes:
            stats['comparisons'][x+'-'+y] = contrast(qs,x,y)
    label = 'full' if full else 'pilot'
    (out/f'{label}.json').write_text(json.dumps(stats,indent=2,ensure_ascii=False)+'\n')
    (out/f'{label}-rankings.jsonl').write_text(''.join(json.dumps(q,ensure_ascii=False)+'\n' for q in qs))


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--full',action='store_true',help='全库只跑无生成模型的 A/B/C/P')
    parser.add_argument('--deepseek',action='store_true',help='使用独立保存的 DeepSeek 实验数据')
    args = parser.parse_args()
    main(args.full,args.deepseek)
