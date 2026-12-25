"""可复现的检索对照。复用业务分词、BM25、RRF、主题重排与 BGE 编码，拒绝无向量静默回退。"""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from catalog import Case, catalog
from live import scope, valid
from prepare import CACHE, HERE, ROOT, digest, verify
from app.rag import retrieval as rt
from app.rag.guide_index import DATA
from app.rag.guide_policy import Focus, TOPICS

OUT = ROOT / ".tools/raglab"


def natural():
    cases = []
    for uid, question, gold in json.loads((HERE/"questions.json").read_text()):
        pool = rt.visible_keys(*scope(question), None)
        if not pool or not set(gold) <= set(pool):
            raise ValueError(uid)
        cases.append(Case(uid,question,gold,pool,"guides"))
    return cases


def score(gold, order, k=3):
    """多证据题按覆盖比例打分，完整命中须找齐。无答案题只统计选证拒答。"""
    if not gold or len(set(order))!=len(order):
        raise ValueError("空标签或重复候选")
    hits = [i for i,key in enumerate(order[:k],1) if key in gold]
    dcg = lambda indexes: sum(1/math.log2(i+1) for i in indexes)
    return dict(hit1=int(1 in hits), hit3=int(bool(hits)), recall3=len(hits)/len(gold),
                complete3=int(len(hits)==len(gold)), precision3=len(hits)/k,
                mrr3=1/hits[0] if hits else 0, ndcg3=dcg(hits)/dcg(range(1,min(len(gold),k)+1)))


def metrics(rows):
    scored = [score(row["gold"],row["top"]) for row in rows if row["gold"]]
    return dict(n=len(scored), complete=sum(x["complete3"] for x in scored),
                **{key:round(sum(x[key] for x in scored)/len(scored),5) for key in scored[0]},
                p95_ms=round(float(np.percentile([r["ms"] for r in rows],95)),3))


class CrossEncoder:
    """直接给问题和候选配对打分，和主题重排看同一个候选池。"""
    def __init__(self):
        directory = CACHE/"bge-reranker-base"
        self.tokenizer = Tokenizer.from_file(str(directory/"tokenizer.json"))
        self.tokenizer.enable_padding(pad_id=self.tokenizer.token_to_id("<pad>"),pad_token="<pad>")
        self.tokenizer.enable_truncation(max_length=512)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        self.model = ort.InferenceSession(str(directory/"model_quantized.onnx"),options,
                                          providers=["CPUExecutionProvider"])

    def rank(self, question, keys, texts):
        batch = self.tokenizer.encode_batch([(question,texts[key]) for key in keys])
        inputs = {k: np.asarray([getattr(x,a) for x in batch],dtype=np.int64)
                  for k,a in (("input_ids","ids"),("attention_mask","attention_mask"))}
        logits = self.model.run(["logits"],inputs)[0].reshape(-1)
        if len(logits)!=len(keys) or not np.isfinite(logits).all():
            raise ValueError("重排输出异常")
        return [keys[i] for i in np.argsort(-logits,kind="stable")]


def measure(fn,*args):
    start = perf_counter()
    result = fn(*args)
    return result, (perf_counter()-start)*1000


def experiment(full,live):
    extra, tags, synthetic = catalog()
    texts, topics = {**rt.TEXTS,**extra}, {**TOPICS,**tags}
    supplement = SimpleNamespace(counts={k:Counter(rt.terms(t)) for k,t in extra.items()})
    groups = {"guides":natural(),"catalog":synthetic}
    rows = {name:{} for name in groups}
    models = {"small":rt.encoder()}
    if models["small"] is None:
        raise ValueError("请先运行 scripts/fetch-embeddings")
    if full:
        verify()
        models.update({size:rt.LocalEncoder(CACHE/f"bge-{size}-zh-v1.5") for size in ("base","large")})
        cross = CrossEncoder()
        cross.rank("预热",list(texts)[:3],texts)
    vector_index = {}
    for name, model in models.items():
        keys = list(extra)
        matrix = np.concatenate([model.encode([texts[k] for k in keys[n:n+16]]) for n in range(0,len(keys),16)])
        vector_index[name] = {**model.index, **dict(zip(keys,matrix))}
        print("索引完成",name,matrix.shape,flush=True)
    all_keys = list(texts)
    global_matrix = np.stack([vector_index["small"][key] for key in all_keys])

    for group, cases in groups.items():
        for c in cases:
            q, pool = c.question,c.pool
            def save(strategy, order, ms, **kwargs):
                if len(set(order)) != len(order):
                    raise ValueError("重复候选")
                rows[group].setdefault(strategy,[]).append(dict(
                    id=c.id, gold=c.gold, pool=len(pool), top=order[:3],ms=round(ms,4),**kwargs))
            def sparse(query, keys):
                return rt.lexical(query,keys,supplement if group=="catalog" or keys is all_keys else None)
            def semantic(query, name="small"):
                vector = models[name].encode([query])[0]
                return sorted(pool,key=lambda key:float(vector_index[name][key]@vector),reverse=True),vector
            def global_dense(vec):
                return [all_keys[i] for i in np.argsort(-(global_matrix@vec),kind="stable")]
            bm,tb = measure(sparse,q,pool)
            save("bm25",bm,tb)
            (dense,vector),td = measure(semantic,q)
            save("small",dense,td)
            rrf,tf = measure(rt.fuse,bm,dense)
            total = tb+td+tf
            save("rrf",rrf,total)
            focus = Focus(Focus.from_question(q).required,topics=topics)
            ordered,ts = measure(focus.rerank,rrf)
            save("topic",ordered,total+ts)
            if group=="guides":
                p,v,os_name = scope(q)
                check = rt.rankings(q,p,v,platform=os_name)
                if (bm,dense,rrf)!=(check["bm25"],check["dense"],check["hybrid"]):
                    raise ValueError(f"{c.id} 实验与业务检索结果不一致")
            for name in list(models)[1:]:
                (order,_),ms = measure(semantic,q,name)
                save(name,order,ms)
            gb,gtb = measure(sparse,q,all_keys)
            gd,gtd = measure(global_dense,vector)
            gf,gtf = measure(rt.fuse,gb,gd)
            save("unfiltered_rrf",gf,gtb+td+gtd+gtf,global_pool=len(all_keys))
            if full:
                order,ms = measure(cross.rank,q,rrf,texts)
                save("cross",order,total+ms)
            if live and group=="guides":
                def read(kind):
                    result = json.loads((live/f"{c.id}-{kind}.json").read_text())
                    if (result["hashes"] != {p.name:digest(p) for p in
                            [HERE/"questions.json", HERE/"live.py",DATA/"guides.json",DATA/"engines.json"]}
                            or not valid(kind,result["data"],len(rrf))):
                        raise ValueError(c.id)
                    return result
                rank,rewrite = read("rank"),read("rewrite")
                if rrf!=rank["keys"]:
                    raise ValueError("模型看见的候选不一致")
                order,chosen = [[rrf[i-1] for i in rank["data"][tag]] for tag in ("order","selected")]
                save("llm",order,total+rank["ms"],selected=chosen,tokens=rank["tokens"],model=rank["model"])
                def search(query):
                    return rt.fuse(sparse(query,pool),semantic(query)[0])
                for name,queries in [("rewrite",[rewrite["data"]["query"]]),("split",rewrite["data"]["parts"])]:
                    result,ms = measure(lambda:rt.fuse(*(search(q2) for q2 in queries)))
                    save(name,result,rewrite["ms"]+ms,tokens=rewrite["tokens"])
        print("已评测",group,len(cases),flush=True)
    return rows,groups


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full",action="store_true",help="增加 base、large 和交叉编码器")
    parser.add_argument("--replay",type=Path,help="重放 live.py 的结果，不发起网络调用")
    parser.add_argument("--out",type=Path,default=OUT/"results")
    args = parser.parse_args()
    rows,groups = experiment(args.full,args.replay)
    args.out.mkdir(exist_ok=True,parents=True)
    files = [HERE/"sources.jsonl",HERE/"questions.json",*sorted(HERE.glob("*.py")),
             DATA/"guides.json",DATA/"engines.json",DATA/"topics.json",
             *(ROOT/"agent/app/rag"/name for name in ["retrieval.py","guide_policy.py","guide_scope.py"]),
             rt.MODEL/"model_quantized.onnx",rt.MODEL/"tokenizer.json"]
    report = {"sha256":{str(p.relative_to(ROOT)):digest(p) for p in files},
              "numpy":np.__version__,"onnxruntime":ort.__version__}
    for group,methods in rows.items():
        report[group] = {name:metrics(values) for name,values in methods.items()}
        print(group,{name:m["complete"] for name,m in report[group].items()})
        if "llm" in methods:
            report["selection"] = {label:dict(
                exact=sum(set(v["gold"])==set(v["selected"]) for v in methods["llm"] if bool(v["gold"])==flag),
                total=sum(bool(v["gold"])==flag for v in methods["llm"]))
                for label,flag in [("positive",True),("negative",False)]}
        with (args.out/f"{group}.jsonl").open("w") as f:
            for i,c in enumerate(groups[group]):
                detail = {name:{k:v for k,v in values[i].items() if k not in {"id","gold","pool"}}
                          for name,values in methods.items()}
                f.write(json.dumps({**vars(c),"methods":detail},ensure_ascii=False)+"\n")
    (args.out/"metrics.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")


if __name__ == "__main__":
    main()
