"""生成无外部依赖的本地对照页。只包含评测题、相关候选原文和实验排名。"""
import argparse
import json
from pathlib import Path

from prefixes import OUT, kc
from deepseek_prefixes import DEST


def main(out=OUT):
    rows, _, parts = kc.read()
    examples = {}
    px = {r['id']:r['prefix'] for r in map(json.loads,(out/'prefixes.jsonl').read_text().splitlines())}
    runs = {}
    for label in ['pilot','full']:
        stats = json.loads((out/f'{label}.json').read_text())
        questions = list(map(json.loads,(out/f'{label}-rankings.jsonl').read_text().splitlines()))
        runs[label] = dict(stats=stats,qs=questions)
        for q in questions:
            for i in q['gold']+[p for a in q['results'].values() for p in a['top5']]:
                if i in examples:
                    continue
                if i in parts:
                    key,h,v = parts[i]
                    examples[i] = [rows[key]['title'],h,v,px.get(i)]
                else:
                    local = [f'{parts[k][1]} · {prefix or "超长，已舍弃"}' for k,prefix in sorted(px.items())
                             if k.startswith(i+':')]
                    examples[i] = [rows[i]['title'],'整篇回读',rows[i]['body'],'\n'.join(local)]
    data = json.dumps(dict(runs=runs,examples=examples,labels=kc.LABELS),ensure_ascii=False,
                      separators=(',',':')).replace('<',r'\u003c')
    source = Path(__file__).with_name('view.html').read_text()
    (out/'index.html').write_text(source.replace('/*DATA*/',data))


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--deepseek',action='store_true')
    main(DEST if parser.parse_args().deepseek else OUT)
