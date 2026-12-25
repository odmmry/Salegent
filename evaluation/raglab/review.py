"""只读复核。复算已保存的名次，按问题或资料页配对比较，离线重放不再次请求模型。"""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import numpy as np

from bench import metrics, natural, OUT
from catalog import catalog
from prepare import ROOT, digest

ARCHIVE = ROOT/"docs/experiments/retrieval-v2"


def paired(rows, first, second):
    """同一产品的模板题同时抽样，避免把同一资料页的派生问法视作相互独立。"""
    deltas = defaultdict(list)
    for row in rows:
        if not row["gold"]:
            continue
        def complete(method):
            return int(set(row["gold"]) <= set(row["methods"][method]["top"]))
        group = row["id"].split("-")[0]
        deltas[group].append(complete(second)-complete(first))
    values = np.array([np.mean(v) for v in deltas.values()])
    samples = np.random.default_rng(20261221).choice(values,(5000,len(values))).mean(axis=1)
    return dict(won=sum(x==1 for g in deltas.values() for x in g),
                lost=sum(x==-1 for g in deltas.values() for x in g),
                interval_pp=np.round(np.percentile(samples,[2.5,97.5])*100,2).tolist())


def check(folder):
    report = json.loads((folder/"metrics.json").read_text())
    for name, expected in report["sha256"].items():
        path = ROOT/name
        if path.parts[-3:-1] == ("models","bge-small-zh-v1.5") and not path.exists():
            continue
        if digest(path)!=expected:
            raise ValueError(f"快照与当前输入不同 {name}")
    for group,cases in [("guides",natural()),("catalog",catalog()[2])]:
        rows = [json.loads(line) for line in (folder/f"{group}.jsonl").read_text().splitlines()]
        if len(rows)!=len(cases):
            raise ValueError(group)
        for row,c in zip(rows,cases,strict=True):
            if any(row[k]!=v for k,v in vars(c).items()):
                raise ValueError(c.id)
            for name,detail in row["methods"].items():
                top = detail["top"]
                if (name!="unfiltered_rrf" and not set(top)<=set(c.pool)) or len(top)>3:
                    raise ValueError((c.id,name))
        print(group,len(rows))
        for name,expected in report[group].items():
            actual = metrics([dict(gold=row["gold"],**row["methods"][name]) for row in rows])
            if actual != expected:
                raise ValueError((name,actual,expected))
            print(name,actual["complete"],actual["recall3"],actual["mrr3"],actual["p95_ms"])
        for a,b in [("bm25","rrf"),("rrf","topic"),("rrf","cross"),("small","large"),("rrf","llm")]:
            if b in report[group]:
                print(a,b,paired(rows,a,b))
        if "llm" in report[group]:
            for flag,key in [(True,"positive"),(False,"negative")]:
                subset = [r for r in rows if bool(r["gold"])==flag]
                exact = sum(set(r["gold"])==set(r["methods"]["llm"]["selected"]) for r in subset)
                if dict(total=len(subset),exact=exact)!=report["selection"][key]:
                    raise ValueError(key)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder",type=Path,default=ARCHIVE)
    parser.add_argument("--unpack",action="store_true",help="将公开模型输出解包到 .tools/raglab/replay")
    args = parser.parse_args()
    if args.unpack:
        dest = OUT/"replay"
        dest.mkdir(exist_ok=True,parents=True)
        payload = json.loads((args.folder/"live.json").read_text())
        for case in natural():
            for kind in ("rewrite","rank"):
                key = f"{case.id}-{kind}"
                (dest/f"{key}.json").write_text(json.dumps(payload[key],ensure_ascii=False))
    check(args.folder)
