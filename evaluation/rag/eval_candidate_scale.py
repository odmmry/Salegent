"""离线控制候选规模。原始快照和新增来源分组统计，不调用聊天模型。"""
from collections import Counter
from dataclasses import replace
from hashlib import sha256
import json
from statistics import mean

from eval_bge_ablation import ROOT, catalog, compare, digest, index, rt, signature
from catalog import LABELS, LEVEL, PLATFORM, sources

OUT = ROOT / ".tools/raglab/candidate-scale"
DATA = ROOT / "samples/knowledge-v1/products.jsonl"
BASE = ROOT / "docs/experiments/bge-ablation/catalog.jsonl"
SIZES = (10, 20, 50, 100)


def expanded_sources():
    """按原始链接去重。旧资料沿用旧快照，新增表格按平台、档位和属性还原。"""
    original = sources()
    known = {r["url"] for r in original}
    labels = {v:k for k,v in LABELS.items()}
    levels = {v:k for k,v in LEVEL.items()}
    systems = {v:k for k,v in PLATFORM.items()}
    extra = []
    for row in map(json.loads, DATA.read_text().splitlines()):
        url = row["sources"][0]["url"]
        if url in known:
            continue
        if row["category"] != "game" or row["kind"] != "table":
            raise ValueError(row["key"])
        specs = {}
        for line in row["body"].splitlines()[1:]:
            group, label, text = line.split(" | ", 2)
            system, level = group.split()
            field = ".".join([systems[system], levels[level], labels[label]])
            if field in specs:
                raise ValueError((url, field))
            specs[field] = text
        extra.append(dict(id="s"+url.rstrip("/").split("/")[-1], product=row["title"],
                          family="game", url=url, specs=specs))
    records = original + extra
    for field in ("id", "url", "product"):
        if len({r[field] for r in records}) != len(records):
            raise ValueError("重复的资料标识 " + field)
    return original, extra


def pools(case, records, by_source):
    """先保留本题范围，再放入同产品其他平台、相似产品的规格。排序不使用检索分数。"""
    uid, platform = case.pool[0].split(".")[:2]
    title = set(rt.terms(records[uid]["product"]))

    def tie(key):
        return sha256((case.id + "/" + key).encode()).digest()

    def similarity(other):
        tokens = set(rt.terms(records[other]["product"]))
        return (other != uid, records[other]["family"] != case.group,
                -len(title & tokens) / len(title | tokens), tie(other))

    local = set(case.pool)
    negatives = sorted(local.difference(case.gold), key=tie)
    for source in sorted(records, key=similarity):
        extra = [k for k in by_source[source] if k not in local]
        negatives.extend(sorted(extra, key=lambda k: (k.split(".")[1] != platform, tie(k))))
        if len(negatives) + len(case.gold) >= max(SIZES):
            break
    # 10 段组可能需要抽掉原范围内的负例。另用独立顺序混排，避免正例天然靠前。
    for size in SIZES:
        keys = case.gold + negatives[:size-len(case.gold)]
        if len(set(keys)) != size or size < len(case.gold):
            raise ValueError((case.id, size))
        yield sorted(keys, key=lambda k: tie("order/" + k))


def positions(pool, gold):
    """仅供后续模型位置实验。移动证据块，其他段落相对顺序不变。"""
    other = [k for k in pool if k not in gold]
    return {name:other[:i] + gold + other[i:] for name, i in
            (("start", 0), ("middle", len(other)//2), ("end", len(other)))}


def metrics(rows, texts):
    result = dict(n=len(rows), mean_pool=round(mean(len(r["pool"]) for r in rows), 3),
                  mean_chars=round(mean(sum(len(texts[k]) for k in r["pool"]) for r in rows), 1))
    for method in rows[0]["methods"]:
        hits = [len(set(r["gold"]).intersection(r["methods"][method]["top"])) / len(r["gold"])
                for r in rows]
        result[method] = dict(recall6=round(mean(hits), 6), complete6=hits.count(1))
    return result


def dump(f, row):
    f.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")


def main():
    model = rt.encoder()
    if model is None:
        raise RuntimeError("缺少本地 BGE-small-zh-v1.5")
    old, extra = expanded_sources()
    records = {r["id"]:r for r in old + extra}
    texts, topics, cases = catalog(records.values())
    by_source = {uid:[] for uid in records}
    for key in texts:
        by_source[key.split(".")[0]].append(key)
    archived = {r["id"]:r for r in map(json.loads, BASE.read_text().splitlines())}
    print("构建本地索引", len(texts), "段", len(cases), "题", flush=True)
    supplement = index(texts, model)
    report = dict(model=signature(), products_sha256=digest(DATA), baseline_sha256=digest(BASE),
                  sources=len(records), chunks=len(texts), questions=len(cases), groups={})
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT/"chunks.json").write_text(json.dumps(texts, ensure_ascii=False))
    with (OUT/"ranks.jsonl").open("w") as ranks, (OUT/"positions.jsonl").open("w") as layouts:
        for group, dataset in (("original", old), ("extra", extra)):
            ids = {r["id"] for r in dataset}
            batch = [c for c in cases if c.id.split("-")[0] in ids]
            rows = {k:[] for k in ["scoped", *SIZES]}
            for i,c in enumerate(batch, 1):
                baseline = compare(c, topics, supplement)
                if group == "original" and baseline != archived[c.id]:
                    raise ValueError("旧题和存档结果不同 " + c.id)
                rows["scoped"].append(baseline)
                dump(ranks, dict(baseline, group=group, condition="scoped"))
                for keys in pools(c, records, by_source):
                    row = compare(replace(c, pool=keys), topics, supplement)
                    rows[len(keys)].append(row)
                    dump(ranks, dict(row, group=group, condition=len(keys)))
                    for name, order in positions(keys, c.gold).items():
                        dump(layouts, dict(id=c.id, size=len(keys), position=name, keys=order))
                if i % 100 == 0:
                    print(group, i, flush=True)
            report["groups"][group] = dict(
                sources=len(ids), chunks=sum(len(by_source[k]) for k in ids),
                scoped_counts=dict(sorted(Counter(len(c.pool) for c in batch).items())),
                results={k:metrics(v, texts) for k,v in rows.items()})
    report["ranks_sha256"] = digest(OUT/"ranks.jsonl")
    report["positions_sha256"] = digest(OUT/"positions.jsonl")
    (OUT/"metrics.json").write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n")
    print(OUT/"metrics.json")


if __name__ == "__main__":
    main()
