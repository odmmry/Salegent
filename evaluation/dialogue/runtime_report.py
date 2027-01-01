"""离线核对 runtime_audit 两份逐轮报告，不需要模型凭证。"""

import argparse
from collections import Counter
import json
from pathlib import Path

from runtime_audit import HISTORY_CASES, RANKING, SCENARIOS, SCORING_MODES


def group(name):
    if name in HISTORY_CASES:
        return "history_diagnostics"
    if name.startswith("probe_rank_"):
        return "rank_diagnostics"
    if name in RANKING:
        return "shopping"
    return "fault_injection" if name.startswith("fault_") else "order_recovery"


def index(report):
    """拒绝缺失、重复、用例长度不符以及故障未注入的报告，防止漏算失败。"""
    trials = report["repeated"]
    records = {}
    for scenario in report["scenarios"]:
        case = scenario["case"]
        key = case, scenario["trial"]
        if key in records or case not in SCENARIOS:
            raise ValueError(f"重复或未知场景 {key}")
        if report.get("scoring") == "outcome" and case.startswith("fault_"):
            raise ValueError("跨架构判分不能包含指定工具的故障注入")
        turns = scenario["turns"]
        if [row["turn"] for row in turns] != list(range(1, len(SCENARIOS[case]) + 1)):
            raise ValueError(f"未完成对话 {key}")
        for row in turns:
            if row["http"] != 200:
                raise ValueError(f"未完成请求 {key}")
            expected = {"fault_arguments_and_cards": [1, 2, 3], "fault_repeat_catalog": [1, 2]}.get(case, [])
            if row["injected"] != expected:
                raise ValueError(f"注入条件不同 {key}")
        if scenario["passed"] != (not any(row["issues"] for row in turns)):
            raise ValueError(f"判分不一致 {key}")
        records[key] = scenario
    expected_keys = {(name, i) for name, _ in records for i in range(1, trials + 1)}
    if not records or set(records) != expected_keys:
        raise ValueError("重复次数不完整")
    return records


def summarize(scenarios):
    rows = [turn for case in scenarios for turn in case["turns"]]
    usage, reads = Counter(), Counter()
    for row in rows:
        usage.update(row["usage"])
        reads.update(row["reads"])
    catalog = {k: reads.pop(k) for k in ("schema", "catalog") if k in reads}
    preference = Counter(row["soft_preference"] for row in rows if "soft_preference" in row)
    result = dict(
        passed=sum(s["passed"] for s in scenarios),
        total=len(scenarios),
        turns=len(rows),
        failed_turns=sum(bool(t["issues"]) for t in rows),
        injected_steps=sum(len(t["injected"]) for t in rows),
        usage=dict(usage),
        order_reads=dict(reads),
    )
    if catalog:
        result["catalog_reads"] = catalog
    if preference:
        result["soft_preference"] = dict(preference)
    return result


def compare(before, after):
    a, b = index(before), index(after)
    mode = before.get("scoring", "strict")
    if (mode not in SCORING_MODES or mode != after.get("scoring", "strict")
            or before.get("scoring_version", 1) != after.get("scoring_version", 1)):
        raise ValueError("判分口径或版本不同")
    if before["model"] != after["model"] or a.keys() != b.keys():
        raise ValueError("模型、场景或重复次数不同")
    result = {}
    for kind in sorted({group(case) for case, _ in a}):
        keys = sorted(k for k in a if group(k[0]) == kind)
        result[kind] = dict(
            before=summarize([a[k] for k in keys]),
            after=summarize([b[k] for k in keys]),
            failures=[f"{name}#{trial}" for name, trial in keys if not b[name, trial]["passed"]],
            regressions=[
                f"{name}#{trial}"
                for name, trial in keys
                if a[name, trial]["passed"] and not b[name, trial]["passed"]
            ],
        )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--strict", action="store_true", help="新版有失败场景则以非 0 状态退出")
    args = parser.parse_args()
    result = compare(*(json.loads(f.read_text()) for f in (args.before, args.after)))
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if args.strict and any(row["failures"] for row in result.values()):
        raise SystemExit(1)
