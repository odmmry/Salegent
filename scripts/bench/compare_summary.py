"""检查同轮基线与实验组是否成对、结果是否一致、SELECT 次数是否符合实现。"""
from pathlib import Path
import json
from statistics import median
import sys


def summary(path):
    rows = [json.loads(line) for line in Path(path).read_text().splitlines()]
    experiment = rows[0]["experiment"]
    repeat = experiment == "repeat"
    variant = {"pool": "pool8", "metadata": "metadata", "repeat": "metadata"}[experiment]
    keys = [("laptop", 100)] if experiment == "pool" else [
        ("all", 100), ("laptop", 10), ("laptop", 100), ("laptop", 200)]
    if repeat:
        keys = [("laptop", 100), ("laptop", 200)]
    rounds = range(1, 3 if repeat else 5)
    index = {(r["kind"], r["clients"], r["round"], r["arm"]): r for r in rows}
    expected = {(kind, n, i, a) for kind, n in keys for i in rounds for a in ("base", variant)}
    if set(index) != expected or len(index) != len(rows):
        raise ValueError("存在缺失或重复的实验窗口")
    for r in rows:
        if (r["experiment"] != experiment or r["n"] <= 0 or r["seconds"] < (20 if repeat else 6)
                or r["errors"] or r["mismatches"] or r["statuses"]
                or not 0 < r["p50"] <= r["p95"] <= r["p99"]
                or abs(r["qps"] * r["seconds"] - r["n"]) > .001*r["qps"]+.01):
            raise ValueError(f"无效窗口或响应与基准不符 {r}")
        if r["selects"] != (2 if r["arm"] == "metadata" else 3) * r["n"]:
            raise ValueError(f"数据库计数含额外访问或缓存未命中 {r}")

    comparisons = []
    for kind, n in keys:
        result = {"kind": kind, "clients": n}
        for arm in ("base", variant):
            group = [index[kind, n, i, arm] for i in rounds]
            count = sum(r["n"] for r in group)
            result[arm] = {k: round(median(r[k] for r in group), 4)
                           for k in ("qps", "p50", "p95", "p99")}
            result[arm].update(requests=count,
                               selects_per_request=sum(r["selects"] for r in group)/count,
                               examined_per_request=round(sum(r["examined"] for r in group)/count, 2),
                               sql_ms_per_request=round(sum(r["db_select_ms"] for r in group)/count, 3))
        for metric in ("qps", "p95", "p99"):
            result[metric+"_change_pct"] = round(100*(result[variant][metric]/result["base"][metric]-1), 2)
            result[metric+"_wins"] = sum(
                (1 if metric=="qps" else -1)*(index[kind,n,i,variant][metric]-index[kind,n,i,"base"][metric])>0
                for i in rounds)
        comparisons.append(result)
    return dict(experiment=experiment,windows=len(rows),requests=sum(r["n"] for r in rows),
                errors=sum(r["errors"] for r in rows),mismatches=sum(r["mismatches"] for r in rows),
                comparisons=comparisons)


if __name__ == "__main__":
    print(json.dumps([summary(p) for p in sys.argv[1:]], indent=2, allow_nan=False))
