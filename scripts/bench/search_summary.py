"""重算十万 SKU 搜索接口的逐窗统计；不跨窗口合并百分位数。"""
import json
import math
from pathlib import Path
from statistics import median
import sys


def summarize(rows):
    keys = {(kind, n, r) for kind in ("all", "laptop") for n in (10, 50, 100, 200)
            for r in (1, 2, 3)}
    index = {(x["kind"], x["clients"], x["round"]): x for x in rows}
    if set(index) != keys or len(rows) != len(keys):
        raise ValueError("压测窗口缺失或重复，不能生成完整报告")
    for row in rows:
        if row["n"] <= 0 or row["seconds"] < 8 or row["errors"] or row["mismatches"] or row["statuses"]:
            raise ValueError(f"无效或存在失败的计时窗口，检查原始结果 {row}")
        if row["selects"] != 3 * row["n"] or row["examined"] <= 0 or row["db_select_ms"] <= 0:
            raise ValueError("专属数据库用户计数与每个请求三次 SELECT 不一致")
        if not math.isclose(row["n"] / row["seconds"], row["qps"], rel_tol=0.0002):
            raise ValueError("QPS 与实际计时不符")
        if not 0 < row["p50"] <= row["p95"] <= row["p99"]:
            raise ValueError("延迟分位数不合法")

    results = []
    for kind in ("all", "laptop"):
        for clients in (10, 50, 100, 200):
            group = [index[kind, clients, r] for r in (1, 2, 3)]
            total = sum(x["n"] for x in group)
            results.append({
                "kind": kind, "clients": clients, "requests": total,
                "median": {field: median(x[field] for x in group)
                           for field in ("qps", "p50", "p95", "p99")},
                "qps_range": [f(x["qps"] for x in group) for f in (min, max)],
                "rows_examined_per_request": round(sum(x["examined"] for x in group) / total, 2),
                "select_ms_per_request": round(sum(x["db_select_ms"] for x in group) / total, 3)
            })
    return {"windows": len(rows), "requests": sum(x["n"] for x in rows),
            "errors": sum(x["errors"] for x in rows),
            "mismatches": sum(x["mismatches"] for x in rows), "groups": results}


if __name__ == "__main__":
    rows = [json.loads(s) for s in Path(sys.argv[1]).read_text().splitlines()]
    print(json.dumps(summarize(rows), indent=2, allow_nan=False))
