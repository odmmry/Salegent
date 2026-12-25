"""离线汇总四组实验。盲评时仅输出原问题、必要上下文和匿名答复，不再调用模型。"""
import argparse
import hashlib
import json
import math
from pathlib import Path
from statistics import median

if __package__:
    from .eval_skills import CASES, EXPECTED_TOOLS, MODES, REVIEW
else:
    from eval_skills import CASES, EXPECTED_TOOLS, MODES, REVIEW


from app.memory.legacy_selection import upgrade


def key(row):
    return row["mode"], row["case"], row["turn"]


def read_rows(path):
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    expected = {(mode, case, turn) for mode in MODES for case, qs in CASES.items()
                for turn in range(1, len(qs)+1)}
    if len(rows) != len(expected) or set(map(key, rows)) != expected:
        raise ValueError("需要完整四组数据，每条消息只能出现一次")
    if len({r["model"] for r in rows}) != 1:
        raise ValueError("对照组模型不一致")
    for r in rows:
        if CASES[r["case"]][r["turn"]-1] != r["question"]:
            raise ValueError("问题与用例版本不符")
        if any(r[k] is None for k in ("input_tokens","output_tokens")):
            raise ValueError("用量缺失，不能计为 0")
    return rows


def review_id(row):
    # 绑定本次具体回复，防止复跑后误用旧评语。
    return hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()[:12]


def blind(rows):
    lookup = {key(r): r for r in rows}
    for row in sorted(rows, key=review_id):
        mode, case, turn = key(row)
        if (case, turn) in REVIEW:
            history = [lookup[mode,case,i]["answer"] for i in range(1,turn)]
            yield dict(id=review_id(row), question=row["question"], prior=history,
                       answer=row["answer"], evidence=row["evidence"])


def hard_constraints(r, turns):
    # 合成商品均为 7599 元，mac 与 pc、old 均有 16GB，small 只有 8GB。
    mode, case, turn = key(r)
    products = r["products"]
    if case == "revision":
        valid = ["mac"] if turn == 1 else ["pc","old"]
        return len(products)==1 and products[0] in valid and r["budget"]==8000 and dict(field="ram_gb",operator="gte",value=16) in upgrade(r["requirements"]).get("filters",[])
    if case in {"selection","interrupt"}:
        if turn == 1:
            return len(set(products))==2 and r["budget"]==8000
        if (case,turn) in {("selection",2), ("interrupt",3)}:
            previous = turns[mode, case, 1]["products"]
            index = 0 if case == "selection" else 1
            return len(previous)>index and products == [previous[index]] and r["action"]=="purchase"
    if case == "conflict" and turn == 2:
        return r["budget"]==8000 and products==["mac"] and not r["requirements"].get("software")
    return None


def correct_tool_route(row):
    """比较每次请求实际使用的工具序列，允许等价通路。只核对工具选择，参数效果看业务结果。"""
    case, i, tools = row["case"], row["turn"] - 1, row["tools"]
    if case == "delivery":
        return tools in (["get_fulfillment"], ["inspect_order"])
    if case == "refund" and not i:
        return tools in (["find_purchases"], ["find_purchases", "check_refund"])
    if case == "major":
        return tools in ([], ["research"])
    if case == "ambiguous" and i == 1:
        return tools in ([], ["catalog","show_products"])
    if case == "payment":
        return tools in (["query_payment_status"], ["list_payment_records","query_payment_status"])
    required = EXPECTED_TOOLS[case][i]
    if "search_guide" in required:
        return tools in (["search_guide","cite_guide"], ["search_guide","cite_guide","cite_guide"])
    if "show_products" in required:
        return tools == ["catalog","show_products"]
    return tools == sorted(required)


def summary(rows, reviews):
    turns = {key(r):r for r in rows}
    if {r["id"] for r in blind(rows)} != set(reviews):
        raise ValueError("评语未覆盖本轮全部盲评样本或包含其他批次")
    result = {}
    for mode in MODES:
        group = [r for r in rows if r["mode"]==mode]
        ratings = [reviews[review_id(r)] for r in group if (r["case"], r["turn"]) in REVIEW]
        if any(len(v["points"])!=2 or not set(v["points"]) <= {0,1} for v in ratings):
            raise ValueError("每条须按两项各 0/1 评分")
        hard = [x for r in group if (x:=hard_constraints(r,turns)) is not None]
        times = sorted(r["ms"] for r in group)
        usage = {k:sum(r[k] for r in group) for k in ["input_tokens","output_tokens","calls"]}
        paths = sum(all(r["passed"] for r in group if r["case"]==c) for c in CASES)
        # 统计含手册的轮数。一次可选两份，不能当成两次主动请求。
        trigger = {src:sum(any(s==src for _,s in r["skills"]) for r in group)
                   for src in ("model","tool","static")}
        ok = sum(not (set(r["tools"]) - EXPECTED_TOOLS[r["case"]][r["turn"]-1]) for r in group)
        result[mode] = dict(turns=len(group), passed=sum(r["passed"] for r in group), completed_paths=paths,
                            paths=len(CASES), tools_in_scope=ok, correct_routes=sum(correct_tool_route(r) for r in group), constraints=[sum(hard),len(hard)],
                            rating=[sum(sum(v["points"]) for v in ratings),len(ratings)*2],
                            redundant_questions=sum(v["redundant"] for v in ratings), reviewed=len(ratings),
                            median_ms=median(times), p95_ms=times[math.ceil(len(times)*.95)-1],
                            triggered=trigger, total_tokens=usage["input_tokens"]+usage["output_tokens"], **usage)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("--reviews", type=Path, help="不传时输出盲评样本")
    args = parser.parse_args()
    rows = read_rows(args.data)
    if args.reviews:
        print(json.dumps(summary(rows,json.loads(args.reviews.read_text())),indent=2))
    else:
        for item in blind(rows):
            print(json.dumps(item, ensure_ascii=False))
