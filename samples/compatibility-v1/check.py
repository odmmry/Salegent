"""离线验证结构化需求和证据的匹配，不解析用户原话，也不调用模型。"""
import csv
import sys
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent


sys.path.insert(0, str(ROOT.parents[1] / "agent"))
from app.shopping.compatibility import evaluate


def main():
    evidence = json.loads((ROOT / "evidence.json").read_text(encoding="utf-8"))
    cases = json.loads((ROOT / "cases.json").read_text(encoding="utf-8"))
    with (ROOT.parent / "catalog-v1/catalog.csv").open(encoding="utf-8") as file:
        platforms = {row["sku_id"]: row["os"].split()[0] for row in csv.DictReader(file)}
    facts = evidence["facts"]
    for fact in facts:
        assert fact["source"] in evidence["sources"] and type(fact["supported"]) is bool

    states = {}
    for case in cases:
        previous = states[case["previous"]] if "previous" in case else {}
        current = previous | case["requirements"]
        states[case["id"]] = current
        result = evaluate(current, platforms[case["sku"]], facts)
        assert result == case["expected"], (case["id"], result)
        print(case["id"], case["sku"], result)

    # 人工制造矛盾，验证证据顺序不会改变判定。不写入正式资料。
    conflict = dict(states["V3"], platform="macOS", supported=True)
    for fixture in ([conflict] + facts, facts + [conflict]):
        assert evaluate(states["V3"], "macOS", fixture) == "UNKNOWN"
    print("conflict and reverse order OK")


if __name__ == "__main__":
    main()
