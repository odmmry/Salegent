"""从每个实验独立的 JSONL 重算分组统计，绝不把各组百分位数当成所有请求的百分位数。"""

import json
import sys
from pathlib import Path
from statistics import median

MODES = ("mysql", "jvm", "redis", "both")


def summarize(rows):
    if not rows:
        raise ValueError("没有测量结果")
    groups = {}
    for x in rows:
        group = groups.setdefault((x["sku"], x["workers"]), {})
        key = (x["round"], x["mode"])
        if key in group or x["mode"] not in MODES or not x["n"]:
            raise ValueError(f"重复或无效测量 {key}")
        if x["errors"] or x["mismatches"]:
            raise ValueError(f"有错误响应，不能只分析成功的部分 {x}")
        group[key] = x
    output = []
    for (sku, workers), group in sorted(groups.items()):
        indices = sorted({i for i, _ in group})
        if len(group) != len(indices) * len(MODES):
            raise ValueError("对照不完整")
        if (
            indices != list(range(1, len(indices) + 1))
            or len({r["bytes"] for r in group.values()}) != 1
        ):
            raise ValueError("缺轮或返回体长度不一致")
        base = [group[i, "mysql"]["p95"] for i in indices]
        for mode in MODES:
            seq = [group[i, mode] for i in indices]
            values = [x["p95"] for x in seq]
            improvements = [100 * (1 - y / x) for x, y in zip(base, values)]
            fields = ("p50", "p95", "p99", "qps", "java_cpu_pct", "rss_after_mb")
            output.append(
                {
                    "sku": sku,
                    "workers": workers,
                    "mode": mode,
                    "windows": len(seq),
                    "n": sum(x["n"] for x in seq),
                    "p95_min": min(values),
                    "p95_max": max(values),
                    "medians": {k: round(median(x[k] for x in seq), 3) for k in fields},
                    "paired_p95_reduction_pct": round(median(improvements), 2),
                    "faster_windows": sum(v > 0 for v in improvements),
                    "spec_selects": sum(x["spec_selects"] for x in seq),
                    "redis_hits": sum(x["redis_hits"] for x in seq),
                    "redis_misses": sum(x["redis_misses"] for x in seq),
                }
            )
    return output


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("cache_report.py PATH/TO/runs.jsonl [...]")
    all_rows = []
    for arg in sys.argv[1:]:
        path = Path(arg)
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        # 归档文件按实验名校验，以免把中断的测试当成全量数据。
        expected = {
            "primary": ({(22, 8)}, 5, 60),
            "gradient": ({(22, w) for w in (1, 32, 64)}, 3, 10),
            "scale": ({(sku, 8) for sku in (1000, 10000)}, 3, 10),
        }.get(path.stem)
        if expected:
            cells, rounds, seconds = expected
            required = {
                (s, w, i, m)
                for s, w in cells
                for i in range(1, rounds + 1)
                for m in MODES
            }
            found = {(x["sku"], x["workers"], x["round"], x["mode"]) for x in rows}
            if found != required or any(x["seconds"] < seconds for x in rows):
                raise ValueError(f"未完整运行 {path}")
        all_rows.extend(rows)
    print(json.dumps(summarize(all_rows), indent=2))
