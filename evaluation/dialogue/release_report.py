"""汇总指定的一次完整运行。只持久化指标、场景编号和分类，不输出对话、账号、追踪 ID 或原始日志。"""
import argparse
from collections import Counter
import json
from math import ceil
from pathlib import Path
import statistics
from eval_chat import CASES, SUITES, summary, stability

ROOT = Path(__file__).resolve().parents[2]


def usage(turns, logfile):
    """按 trace 汇总接口上报的 Token，无法推断供应商最终扣费。日志缺失时标记覆盖率，不把缺失算作零消耗。"""
    ids = {t["trace"].split("#")[-1] for t in turns if t.get("trace")}
    tokens, retries = Counter(), 0
    calls = inputs = outputs = hits = unknown = missing = 0
    if logfile.is_file():
        with logfile.open(errors="replace") as f:
            for line in f:
                if "salegent_llm_seconds" not in line and "inference_retry" not in line:
                    continue
                try:
                    row=json.loads(line[line.index("{"):])
                except ValueError:
                    continue
                tid = row.get("trace_id") if isinstance(row, dict) else None
                if not isinstance(tid, str) or tid not in ids:
                    continue
                if row.get("event")=="inference_retry":
                    retries+=1
                if row.get("event") != "salegent_llm_seconds":
                    continue
                inp, out = row.get("input_tokens"), row.get("output_tokens")
                if any(type(n) is not int or n < 0 for n in (inp, out)):
                    missing += 1
                    continue
                calls += 1
                inputs += inp
                outputs += out
                tokens[tid] += inp + out
                cached = row.get("cached_input_tokens")
                if type(cached) is int and 0 <= cached <= inp:
                    hits += cached
                else:
                    unknown += inp
    return dict(turns_with_usage=len(tokens), measured_turns=len(turns), retries_seen=retries,
                calls_with_usage=calls, events_without_usage=missing,
                input_tokens=inputs if calls else None, output_tokens=outputs if calls else None,
                cached_input_tokens=hits if calls and (unknown < inputs or not inputs) else None,
                uncached_input_tokens=inputs-unknown-hits if calls and (unknown < inputs or not inputs) else None,
                unclassified_input_tokens=unknown if calls else None,
                median_reported_tokens=statistics.median(tokens.values()) if tokens else None)


def aggregate(report):
    rows=report["results"]
    repeat=report["stability"]["repeats"]
    if type(repeat) is not int or not 1 <= repeat <= 10:
        raise ValueError("重复次数无效")
    expected={(case,i) for case in CASES for i in range(1,repeat+1)}
    if len(rows)!=len(expected) or {(r["case"],r["trial"]) for r in rows}!=expected:
        raise ValueError("报告未完整覆盖当前评测集及其重复轮次")
    for row in rows:
        plan=CASES[row["case"]]
        if row["status"] not in {"pass", "fail", "error", "blocked"}:
            raise ValueError("未知的场景结果")
        # 缺少判定结果不能等同于“检查通过”。没有目录指纹时也无法比较两次运行。
        if row["status"]=="pass" and (not row.get("catalog_sha256") or len(row["turns"])!=len(plan) or any(
                t.get("issues") != [] or t.get("http")!=200 or t.get("question")!=q or t.get("expected")!=criteria
                for t,(q,criteria) in zip(row["turns"],plan))):
            raise ValueError("场景与当前验收条件不符")
    all_turns=[t for row in rows for t in row["turns"]]
    times=sorted(t["ms"] for t in all_turns if t.get("http")==200)
    groups={name:summary([r for r in rows if r["case"] in cases]) for name,cases in SUITES.items()}
    return dict(started=report["started"],jobs=report.get("concurrency"),totals=summary(rows),
                groups=groups,stability=stability(rows,repeat),
                p50_ms=times[ceil(len(times)*.5)-1] if times else None,
                usage=usage(all_turns,ROOT/".tools/dev-assistant.log"),
                failures=[dict(case=r["case"],trial=r["trial"],status=r["status"],
                               issues=[issue for t in r["turns"] for issue in t.get("issues",[])])
                          for r in rows if r["status"]!="pass"])


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report",type=Path)
    args=parser.parse_args()
    data=aggregate(json.loads(args.report.read_text()))
    out=ROOT/".tools/eval"/("summary-"+args.report.stem+".json")
    out.write_text(json.dumps(data,ensure_ascii=False,indent=2))
    print(out)
    print(data["totals"],data["stability"],data["usage"])
    raise SystemExit(int(bool(data["failures"]) or data["stability"]["excluded"]>0))
