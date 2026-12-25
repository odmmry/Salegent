"""核对重跑与首轮的可比性，只读本地文件。"""
import json
from benchmark import QUESTIONS, contrast, metrics, questions, read_prefixes
from deepseek_prefixes import DEST, MODEL
from prefixes import OUT, corpus, digest, kc


def lines(path):
    return [json.loads(x) for x in path.read_text().splitlines()]


def verify_run(label):
    previous = json.loads((OUT/f'{label}.json').read_text())
    current = json.loads((DEST/f'{label}.json').read_text())
    for field in ('questions_sha256','bge','pools','documents','chunks','repetitions'):
        assert previous[field]==current[field],field
    assert current['questions_sha256']==digest(QUESTIONS.read_text())
    rows,_,parts = corpus() if label=='pilot' else kc.read()
    actual = lines(DEST/f'{label}-rankings.jsonl')
    old = lines(OUT/f'{label}-rankings.jsonl')
    for q,original,expected in zip(actual,old,questions(rows,parts),strict=True):
        for key,val in expected.items():
            assert q[key]==original[key]==val
        for arm in 'ABCP':
            assert q['results'][arm]==original['results'][arm], (q['q'],arm)
        for result in q['results'].values():
            assert len(set(result['top5']))==5
            for gold,pos in zip(q['gold'],result['ranks'],strict=True):
                assert pos>=1
                assert (result['top5'][pos-1]==gold if pos<=5 else gold not in result['top5'])
    for arm,stats in current['arms'].items():
        assert all(stats[k]==v for k,v in metrics(actual,arm).items())
    for pair,values in current['comparisons'].items():
        assert contrast(actual,*pair.split('-'))==values
    print(label,len(actual),'questions, unchanged baseline rankings')


def verify_generation():
    rows,_,parts = corpus()
    px = read_prefixes(rows,parts,DEST)
    old = read_prefixes(rows,parts)
    assert px.keys()==old.keys()
    assert all(r['model']==MODEL and r['prompt_sha256']==old[i]['prompt_sha256'] for i,r in px.items())
    assert sum(r['completed'] for r in lines(DEST/'runs.jsonl'))==len(px)
    summary = json.loads((DEST/'pilot.json').read_text())['generation']
    for field in ('input','output','attempts'):
        assert summary[field]==sum(r[field] for r in px.values())
    ids = [i for i in px if i.startswith('bl-')]
    hits = sum(rows[parts[i][0]]['title'].split('RTX ')[1][:4] in px[i]['prefix'] for i in ids)
    print('verified',len(px),'inputs; Blender model numbers retained',hits,'/',len(ids))


if __name__=='__main__':
    verify_generation()
    verify_run('pilot')
    verify_run('full')
