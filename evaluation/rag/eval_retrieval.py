"""离线对照原始问题的排名。每条问题独立标注一个目标段落，不以相似度分数作正确性标准。"""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))
from app.rag.retrieval import DOCS, encoder, rankings


def measure(rows, strategy):
    ranks = [row["ranks"][strategy] for row in rows]
    return dict(top1=sum(r == 1 for r in ranks), top3=sum(0 < r <= 3 for r in ranks),
                mrr=round(sum(1 / r for r in ranks if r) / len(rows), 4))


def evaluate(queries, scoped):
    rows = []
    for question, target in queries:
        doc = DOCS[target]
        scope = dict(product=doc["product"], release=doc["release"]) if scoped else {}
        orders = rankings(question, **scope)
        if not orders["dense"]:
            raise RuntimeError("向量不可用，无法进行三路对比")
        ranks = {name: order.index(target) + 1 if target in order else 0 for name, order in orders.items()}
        rows.append(dict(question=question, target=target, ranks=ranks))
    return dict(metrics={s: measure(rows, s) for s in ("bm25","dense","hybrid")}, results=rows)


if __name__ == "__main__":
    if encoder() is None:
        raise SystemExit("请先运行 scripts/fetch-embeddings 准备本地模型")
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--set", choices=("queries","paraphrases"), default="queries")
    name = parser.parse_args().set
    queries = json.loads((ROOT / f"samples/software-guides-v1/{name}.json").read_text(encoding="utf-8"))
    report = {name: evaluate(queries, scoped) for name, scoped in (("global",False),("known_scope",True))}
    path = ROOT / ".tools/eval/retrieval" / ("latest.json" if name=="queries" else name+".json")
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(len(queries), "queries")
    for name, data in report.items():
        print(name, data["metrics"])
    print(path)
