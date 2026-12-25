"""同一批检索题，比较固定主题重排下有无 BGE 的差异。仅用本机文件和模型。"""
from collections import Counter
from pathlib import Path
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "raglab"))
from bench import Focus, TOPICS, catalog, natural, rt, score
from prepare import ROOT, digest
from review import ARCHIVE, paired
from app.knowledge.snapshot import Supplement
from app.rag.retrieval import signature

OUT = ROOT / ".tools/raglab/bge-ablation"


def index(texts, model):
    """给独立实验商品建临时内存索引，不改商城的知识库。"""
    keys = list(texts)
    vectors = {}
    for i in range(0, len(keys), 16):
        batch = keys[i:i+16]
        matrix = model.encode([texts[key] for key in batch])
        for key, vec in zip(batch, matrix, strict=True):
            vectors[key] = (signature()+":"+key, vec.astype("<f4").tobytes())
    counts = {key:Counter(rt.terms(texts[key])) for key in keys}
    return Supplement({}, {}, {}, counts, vectors, ())


def compare(case, topics, supplement):
    ranks = rt.rank_candidates(case.question, case.pool, supplement)
    if set(ranks["dense"]) != set(case.pool):
        raise RuntimeError(f"{case.id} 未执行完整向量检索，拒绝静默降级")
    focus = Focus(Focus.from_question(case.question).required, topics=topics)
    # BM25 只对有词项匹配的段落打分。不要用向量结果补齐纯 BM25 组。
    result = {"bm25":ranks["bm25"], "rrf":ranks["hybrid"]}
    for source, name in (("bm25","bm25_topic"), ("rrf","topic")):
        result[name] = focus.rerank(result[source], limit=6)
    return dict(id=case.id, question=case.question, gold=case.gold, pool=case.pool,
                methods={name:dict(top=keys[:6]) for name, keys in result.items()})


def summarize(rows, k):
    """沿用原实验的逐题等权计分，另按题配对统计完整命中变化。"""
    positive = [dict(r,methods={m:dict(top=v["top"][:k]) for m,v in r["methods"].items()})
                for r in rows if r["gold"]]
    result = {}
    for method in positive[0]["methods"]:
        ratings = [score(r["gold"],r["methods"][method]["top"],k) for r in positive]
        # 旧计分器的键名固定含 3，输出时按实际传入的 k 标记。
        result[method] = {
            "complete":sum(v["complete3"] for v in ratings),
            "recall":sum(v["recall3"] for v in ratings)/len(ratings),
            "ndcg":sum(v["ndcg3"] for v in ratings)/len(ratings)}
    diffs = {"better":[], "worse":[]}
    for r in positive:
        counts = [len(set(r["gold"]) & set(r["methods"][m]["top"])) for m in ("bm25_topic","topic")]
        if counts[0] != counts[1]:
            diffs["better" if counts[1]>counts[0] else "worse"].append(r["id"])
    return dict(k=k, n=len(positive), pool_gt_k=sum(len(r["pool"])>k for r in positive),
                scores=result, complete_delta=paired(positive,"bm25_topic","topic"), recall_changes=diffs)


def main():
    model = rt.encoder()
    if model is None:
        raise RuntimeError("请先准备本地 BGE-small-zh-v1.5 权重")
    texts, tags, synthetic = catalog()
    topics = {**TOPICS, **tags}
    OUT.mkdir(parents=True, exist_ok=True)
    report = {"retrieval_sha256":digest(Path(rt.__file__)), "model":signature()}
    for name, cases, extra in [("guides",natural(),None), ("catalog",synthetic,index(texts,model))]:
        rows = [compare(c,topics,extra) for c in cases]
        old = [json.loads(line) for line in (ARCHIVE/f"{name}.jsonl").read_text().splitlines()]
        # 旧排名仅用于复核，全部新排名都由本次重新检索产生。
        mismatches = []
        for r, saved in zip(rows,old,strict=True):
            if any(r[field]!=saved[field] for field in ("id","question","pool","gold")):
                raise ValueError("题目、范围或标注变化 "+r["id"])
            if any(r["methods"][m]["top"][:3]!=saved["methods"][m]["top"] for m in ("bm25","rrf","topic")):
                mismatches.append(r["id"])
        report[name] = dict(total=len(rows), archived_top3_mismatch=mismatches,
                            results=[summarize(rows,k) for k in (3,6)])
        (OUT/f"{name}.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False)+"\n" for r in rows))
        print(name, json.dumps(report[name],ensure_ascii=False))
    (OUT/"metrics.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")


if __name__ == "__main__":
    main()
