"""可重复的合成规模实验。只测通过硬约束后的 Python 选集和 JSON 大小，不包含网络、数据库和模型耗时。"""
from pathlib import Path
import sys
import json
from statistics import median
from time import perf_counter
from math import ceil

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"agent"))
from app.shopping.shortlist import shortlist


def size(cards):
    return len(json.dumps(list(cards.values()), ensure_ascii=False,separators=(",",":")).encode())


def run(count, repeats=12):
    rows, models = {}, {}
    for i in range(count):
        sku=f"DEMO-{i:05d}"
        models[sku]=f"Nova {i//4:05d}"
        rows[sku]=dict(sku=sku, name=models[sku], category="laptop",stock=1+i%12,
            yuan=3200+((37*i)%4400),specs=dict(weight_g=1000+(i*53)%1100,
            os="Windows 11",cpu=f"SIM-{i%94}",ram_gb=[8,16,24,32][i%4],ssd_label="512GB"))
    elapsed=[]
    for t in range(repeats):
        name=models[f"DEMO-{(137+t*733)%count:05d}"]
        start=perf_counter()
        result=shortlist(rows,models,f"请把 {name} 和其他便携机型对比一下",[])
        elapsed.append((perf_counter()-start)*1000)
        assert any(r["name"]==name for r in result.values())
        assert len(result)<=24 and set(result)<=set(rows)
    return dict(total=count,retained=len(result),median_ms=round(median(elapsed),2),
                p95_ms=round(sorted(elapsed)[ceil(.95*len(elapsed))-1],2),
                full_bytes=size(rows),selected_bytes=size(result),named_hits=repeats,trials=repeats)


if __name__=="__main__":
    report=[run(n) for n in (22,1000,10000)]
    path=ROOT/".tools/eval/candidate-bench.json"
    path.parent.mkdir(exist_ok=True,parents=True)
    path.write_text(json.dumps(report,indent=2))
    print(report)
