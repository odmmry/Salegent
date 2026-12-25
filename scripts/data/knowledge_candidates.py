"""离线整理与检索候选语料。不连接正式资料库，不调用聊天模型，不修改审核状态。"""
from collections import Counter
from datetime import date, timedelta
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit
import argparse
import json
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))
from app.knowledge.service_docs import ServiceDraft, service_blocks, index_text
from app.rag import retrieval
from app.rag.retrieval import signature
from app.knowledge.snapshot import Supplement

DATA = ROOT / "samples/knowledge-v1"
CACHE = ROOT / ".tools/knowledge-candidates"
LABELS = dict(game="游戏配置",software="Steam 软件",ide="JetBrains",tool="开发与设计软件",
              hardware="Apple 规格",blender="Blender 实测",faq="商城问答",policy="商城规则",case="合成案例")
HOSTS = {"store.steampowered.com","support.apple.com","www.jetbrains.com","opendata.blender.org",
         "developer.android.com","code.visualstudio.com","docs.docker.com","help.sketchup.com"}


def read():
    """技术检查用临时日期测试可入库性。候选没有审核日期或生效日期。"""
    records, texts, parts = {}, {}, {}
    today = date.today()
    for path in sorted(DATA.glob("*.jsonl")):
        for row in map(json.loads, path.read_text().splitlines()):
            key = row["key"]
            if key in records or not row["sources"] or row["category"] not in LABELS:
                raise ValueError(key)
            for source in row["sources"]:
                link = source["url"]
                if not re.fullmatch("[a-f0-9]{64}",source["sha256"]):
                    raise ValueError(key)
                if link.startswith("docs/"):
                    local = (ROOT / link).resolve()
                    if local.parent != ROOT / "docs" or sha256(local.read_bytes()).hexdigest()!=source["sha256"]:
                        raise ValueError(f"{link} 发生变动，需重新核对 {key}")
                elif urlsplit(link).scheme != "https" or urlsplit(link).netloc not in HOSTS:
                    raise ValueError(link)
            if row["category"]=="blender":
                versions = {ref["version"] for ref in row["sources"]}
                rows = [line.split(" | ") for line in row["body"].splitlines()[1:]]
                if len(versions)<5 or {v for v,_,_,_ in rows}!=versions or any(
                        int(n)<10 or float(score)<=0 for _,_,score,n in rows):
                    raise ValueError(key)
            if row["kind"] in {"faq","policy","case"} and row["kind"]!=row["category"]:
                raise ValueError(key)
            doc = ServiceDraft(**{k:row[k] for k in ("key","title","body","kind","topic")},
                               reviewed=str(today),expires=str(today+timedelta(days=1)))
            doc.check()
            records[key] = row
            for i,(heading,value) in enumerate(service_blocks(doc)):
                pid = f"{key}:{i}"
                parts[pid] = key,heading,value
                texts[pid] = index_text(doc,heading,value)
    if not texts:
        raise ValueError("未找到候选资料")
    return records,texts,parts


def local_vectors(texts, model):
    """只缓存向量。模型、分词器或片段变化后按内容重建。"""
    import numpy as np
    CACHE.mkdir(exist_ok=True,parents=True)
    target = CACHE / "vectors.npz"
    sig = signature()
    ids = {k:sig+":"+sha256(s.encode()).hexdigest() for k,s in texts.items()}
    vectors = {}
    if target.exists():
        with np.load(target,allow_pickle=False) as saved:
            vectors.update(zip(saved["keys"].tolist(),saved["vectors"],strict=True))
    missing = {ids[k]:s for k,s in texts.items() if ids[k] not in vectors}
    pairs = sorted(missing.items(),key=lambda p:len(p[1]))
    for i in range(0,len(pairs),24):
        keys,batch = zip(*pairs[i:i+24])
        if any(model.tokenizer.encode(text).overflowing for text in batch):
            raise ValueError(f"分块超出模型窗口 {keys}")
        vectors.update(zip(keys,model.encode(list(batch)),strict=True))
    if missing:
        target_tmp = target.with_suffix(".tmp.npz")
        np.savez(target_tmp,keys=list(vectors),vectors=np.stack(list(vectors.values())))
        target_tmp.replace(target)
    return {k:(v,vectors[v].astype("<f4").tobytes()) for k,v in ids.items()}


def search(q, rows, texts, parts, vectors, category, name):
    """先限制产品，再查参数。近似命中只供人工复核，禁止将首条当作兼容性结论。"""
    choices = {k for k,r in rows.items() if (not category or category==r["category"])
               and (not name or name.casefold() in r["title"].casefold())}
    keys = [p for p in parts if parts[p][0] in choices]
    counts = {p:Counter(retrieval.terms(texts[p])) for p in keys}
    index = Supplement({}, {}, {}, counts, {k:vectors[k] for k in keys}, ())
    ranked = retrieval.rank_candidates(q, keys, index)
    if keys and not ranked["dense"]:
        raise RuntimeError("未能验证语义检索")
    return ranked["hybrid"]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build",action="store_true")
    parser.add_argument("--html", action="store_true", help="生成可以离线打开的资料浏览页")
    parser.add_argument("--query")
    parser.add_argument("--category",choices=list(LABELS))
    parser.add_argument("--name",help="资料标题包含的文字，例如 RTX 4060 Laptop")
    args=parser.parse_args()
    rows,texts,parts=read()
    if not args.query:
        docs=Counter(r["category"] for r in rows.values())
        chunks=Counter(rows[k]["category"] for k,_,_ in parts.values())
        for k in LABELS:
            print(f"{LABELS[k]}  {docs[k]} 份 / {chunks[k]} 段")
        print(f"总计 {len(rows)} 份 / {len(parts)} 段")
    if args.html:
        counts=Counter(k for k,_,_ in parts.values())
        ordered=sorted(rows.values(),key=lambda r:(list(LABELS).index(r["category"]),r["title"]))
        data=dict(labels=LABELS,rows=[dict(r,count=counts[r["key"]]) for r in ordered])
        src=Path(__file__).with_name("knowledge_browser.html").read_text()
        payload=json.dumps(data,ensure_ascii=False,separators=(",",":")).replace("<","\\u003c")
        (DATA/"资料浏览.html").write_text(src.replace("__CORPUS__",payload))
    if args.build or args.query:
        model=retrieval.encoder()
        if model is None:
            raise SystemExit("未找到本地 BGE，请先运行 scripts/fetch-embeddings")
        vectors=local_vectors(texts,model)
        if args.build:
            print(f"本地 BGE 已索引 {len(vectors)} 段")
        if args.query:
            hits=search(args.query,rows,texts,parts,vectors,args.category,args.name)
            if not hits:
                print("未找到符合过滤条件的资料")
            shown=set()
            for p in hits:
                key,heading,value=parts[p]
                r=rows[key]
                if r["kind"] in ("case","policy"):
                    if key in shown:
                        continue
                    value=r["body"]
                refs=[ref["url"] for ref in r["sources"] if ref.get("heading",ref.get("version",heading))==heading]
                print(f"【{LABELS[r['category']]}】{r['title']} · {heading}\n{value}\n{' '.join(refs)}\n")
                shown.add(key if r["kind"] in ("case","policy") else p)
                if len(shown)>=5:
                    break


if __name__=="__main__":
    main()
