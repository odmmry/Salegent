"""离线消融。对照同一候选库，独立测量召回、所有可能的引文组合和版本越界。"""
from argparse import ArgumentParser
from hashlib import sha256
from itertools import combinations
import json
from math import log2
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"agent"))
from app.rag.consult import mentioned, versions
from app.rag.guide_policy import Focus
from app.rag.retrieval import DOCS, MODEL, encoder, rankings

DATA = ROOT/"samples/software-guides-v1"
STRATEGIES = ("bm25", "dense", "hybrid", "reranked")


def metrics(order, target):
    positions = [i for i, key in enumerate(order, 1) if key in target]
    dcg = sum(1/log2(1+i) for i in positions if i <= 3)
    ideal = sum(1/log2(1+i) for i in range(1, min(3,len(target))+1))
    return dict(hit1=int(1 in positions), mrr=1/min(positions) if positions else 0,
                recall3=sum(i<=3 for i in positions)/len(target), ndcg3=dcg/ideal,
                full2=int(target <= set(order[:2])), full3=int(target <= set(order[:3])))


def evaluate(name, query, ids, scope=None):
    # 旧题有些省略产品名或年份，显式注明给定范围。复合题只用问题，不能靠标准答案选产品。
    if not scope:
        products, releases = mentioned(query), versions(query)
        if len(products)!=1 or len(releases)!=1:
            raise ValueError(f"{name} 未给定唯一范围")
        scope = next(iter(products)), next(iter(releases))
    ranks = rankings(query, *scope)
    if any(ranks.values()) and not ranks["dense"]:
        raise RuntimeError("向量检索不可用，无法比较")
    focus = Focus.from_question(query)
    top = focus.rerank(ranks["hybrid"])
    ranks["reranked"] = top + [k for k in ranks["hybrid"] if k not in top]
    target = set(ids)
    row = dict(case=name, target=ids, topics=sorted(focus.required),
               ranking={k:v[:3] for k,v in ranks.items()})
    if target:
        row["scores"] = {k:metrics(v,target) for k,v in ranks.items()}
    # 同一重排后候选集上穷举所有合法编号组合。测策略是否放行，不假设模型会等概率提交。
    groups = [g for n in (1,2) for g in combinations(top,n)]
    incorrect = [g for g in groups if set(g)!=target]
    def accepted(group):
        trimmed = focus.trim(group)
        return set(trimmed) if focus.validate(trimmed) is None else None

    outcomes = [accepted(g) for g in incorrect]
    available = bool(target) and target <= set(top)
    row["citation"] = dict(
        wrong=len(incorrect),
        rejected=outcomes.count(None),
        corrected=outcomes.count(target),
        escaped=sum(x is not None and x != target for x in outcomes),
        correct_available=int(available),
        correct_rejected=int(available and accepted(ids) != target))
    return row


def aggregate(rows):
    pos = [r for r in rows if r["target"]]
    data = dict(count=len(rows), answerable=len(pos))
    if pos:
        data["scores"] = {s:{k:round(sum(r["scores"][s][k] for r in pos)/len(pos),4)
                             for k in pos[0]["scores"][s]} for s in STRATEGIES}
    data["citation"] = {k:sum(r["citation"][k] for r in rows) for k in rows[0]["citation"]}
    data["no_candidate"] = sum(not r["ranking"]["hybrid"] for r in rows)
    return data


def run(holdout=False, blind=False):
    holdout = holdout or blind
    if encoder() is None:
        raise SystemExit("请先运行 scripts/fetch-embeddings")
    groups = {}
    for name in (() if holdout else ("queries","paraphrases")):
        rows = []
        for i,(question,key) in enumerate(json.loads((DATA/f"{name}.json").read_text())):
            doc = DOCS[key]
            rows.append(evaluate(f"{name}_{i}", question, [key], (doc["product"],doc["release"])))
        groups[name+"_known_scope"] = rows

    dataset = "blind" if blind else "holdout" if holdout else "challenge"
    for name,query,ids in json.loads((DATA/f"{dataset}.json").read_text()):
        group = ("unsupported","single","compound")[len(ids)]
        groups.setdefault(group,[]).append(evaluate(name,query,ids))
    rows = [r for g in groups.values() for r in g]
    files = [DATA/f"{name}.json" for name in ("guides","engines","topics",dataset,*(() if holdout else ("queries","paraphrases")))]
    files.append(ROOT/"agent/app/rag/guide_policy.py")
    report = dict(digests={p.name:sha256(p.read_bytes()).hexdigest() for p in files},
                  model=MODEL.name, groups={k:aggregate(g) for k,g in groups.items()},
                  totals=aggregate(rows), results=rows)
    return report


if __name__=="__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--holdout", action="store_true")
    group.add_argument("--blind", action="store_true")
    args=parser.parse_args()
    out=args.out or ROOT/".tools/eval/retrieval"/("blind.json" if args.blind else "holdout.json" if args.holdout else "coverage.json")
    report=run(args.holdout, args.blind)
    out.parent.mkdir(parents=True,exist_ok=True)
    out.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
    for name,row in report["groups"].items():
        print(name,row["count"],{s:x["full2"] for s,x in row.get("scores",{}).items()},row["citation"])
    print(report["totals"])
