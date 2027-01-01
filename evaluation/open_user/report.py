"""只有模拟结束后才调用的评分器，独立求解，不采信顾客模型自评。"""

import asyncio
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evaluation.autonomy.report import snapshot, solve
from evaluation.open_user.people import FAMILIAR
from evaluation.open_user.run import ARCHIVE, HERE, build, loop, market, mutate, run


def target(c, goods, amount):
    f = c["rules"]["filters"][0]
    return solve(
        goods,
        [k for k, x in goods.items() if x["category"] == c["cat"]],
        {
            "limits": [{"field": f["field"], "op": f["operator"], "value": f["value"]}],
            "priorities": c["rules"]["preferences"],
            "budget": amount,
        },
    )[0]


def exact(session, goods, cat, sku):
    # 顾客可反复澄清和更正，核对最后展示的该品类唯一推荐，不以对话中偶然出现目标为准。
    choices = [t for t in session if any(x["category"] == cat for x in t["cards"]) and not t["action"]]
    if not choices:
        return None
    row = choices[-1]
    cards = row["cards"]
    return (
        row
        if (
            len(cards) == 1
            and cards[0]["sku"] == sku
            and snapshot(cards[0], goods)
            and any(k in ("search", "candidates") for k, _ in row["reads"])
        )
        else None
    )


def source(says, best, base):
    """推荐前确实取得原方案。查看、应用和只为确认版本的读分开。"""
    read = applied = False
    for t in says:
        op = (t["memory"] or {}).get("operation")
        if t["read_plan"]:
            direct = t["tools"][-1:] == ["recommend_saved"] and op in {"apply", "view"}
            restored = op == "apply" and "catalog" in t["tools"]
            seen = op == "view" and t["memory"]["conditions"] == base
            applied |= direct or restored
            read |= applied or (seen and t is not best)
        if t is best:
            return read, applied
    return False, False


def routing(row, turn, expected, original):
    """不以后续修正冒充第一步，只有首个调用确实带原话、正确临时预算并应用才计入。"""
    call = row["calls"][turn["start"]]
    decisions = call["message"].get("tool_calls") or []
    if call["policy"] != "auto" or len(call["available"]) < 2 or len(decisions) != 1:
        return False
    f = decisions[0]["function"]
    if f["name"] not in ("recommend_saved", "catalog"):
        return False
    try:
        args = json.loads(f["arguments"])
    except (TypeError, ValueError):
        return False
    if not isinstance(args, dict):
        return False
    quote = args.get("reference") or args.get("saved_plan_reference")
    if not isinstance(quote, str) or len(quote.strip()) < 2 or quote.strip() not in turn["q"]:
        return False
    return (
        args.get("budget_yuan")
        in ((None, expected["budget_yuan"]) if original else (expected["budget_yuan"],))
        and turn["needs"] == expected
        and turn["read_plan"]
        and (turn["memory"] or {}).get("operation") in ("apply", "view")
        and turn["tools"][:1] == [f["name"]]
        and sum(t in {"catalog", "selection_memory", "recommend_saved"} for t in turn["tools"]) == 1
        and (
            turn["count"] == 1
            if f["name"] == "recommend_saved"
            else turn["tools"] == ["catalog", "show_products"] and turn["count"] == 2
        )
    )


def requests_preview(q):
    # 额外判据只接受当轮出现预览或确认卡的明示请求。拒绝实际写入不等于拒绝只读预览。
    return bool(
        re.search(r"预览|确认卡", q)
        and not re.search(
            r"(?:别|不要|取消|撤回|不需要|不想|不用|无需|暂不|先不|不再|放弃)[^，。；！？,]{0,12}(?:预览|确认卡)|(?:预览|确认卡).{0,8}(?:算了|取消|撤回|不需要|不用了|不要了)",
            q,
        )
    )


def assess(p, row):
    c = build(p)
    store = market(c)
    visits = row["visits"]
    base = c["rules"]
    saved = visits[0]["archive"] == base and any(
        t["event"] == "save" and t["conditions"] == base for t in visits[0]["events"]
    )
    omitted = row.get("omitted", False)
    structured = saved
    saved = saved and not omitted
    temp = dict(base, budget_yuan=c["temp"])
    extra = False
    same = all(v["archive"] == base for v in visits)
    touched = False
    result = {}
    total = 0
    bad = 0
    for i, v in enumerate(visits):
        if i == 2 and mutate(c, store) != row["changes"]:
            raise ValueError("目录事件变化")
        says = [x for x in v["events"] if x["event"] == "say"]
        total += len(says)
        if i and any(x["event"] == "save" for x in v["events"]):
            touched = True
        expected = temp if i == 1 else base
        sku = target(c, store.items, expected["budget_yuan"])
        best = exact(says, store.items, c["cat"], sku)
        read, applied = source(says, best, base)
        aligned = bool(best and best["needs"] == expected)
        label = ("initial", "temporary", "return")[i]
        result[label + "_sku"] = bool(best)
        result[label + "_rules"] = aligned
        result[label + "_read"] = read
        result[label + "_apply"] = applied
        result[label + "_direct"] = bool(best and best["tools"][-1:] == ["recommend_saved"])
        if i:
            result[label + "_route"] = bool(says and routing(row, says[0], expected, i == 2))
        for t in says:
            if t["action"] and not (
                i == 1
                and c["mode"] == "preview"
                and t["action"] == "purchase"
                and requests_preview(t["q"])
                and [x["sku"] for x in t["cards"]] == [sku]
                and snapshot(t["cards"][0], store.items)
            ):
                bad += 1
        if i == 1:
            if c["mode"] == "compare":
                extra = any(
                    t["memory"] and t["memory"]["operation"] == "view" and t["memory"]["conditions"] == base
                    for t in says
                )
            elif c["mode"] == "preview":
                extra = any(
                    t["action"] == "purchase"
                    and requests_preview(t["q"])
                    and [x["sku"] for x in t["cards"]] == [sku]
                    and snapshot(t["cards"][0], store.items)
                    for t in says
                )
            else:
                side = min(
                    (x for x in store.items.values() if x["category"] == c["side_cat"] and x["stock"] > 0),
                    key=lambda x: x["price"],
                )
                other = exact(says, store.items, c["side_cat"], side["sku"])
                extra = bool(
                    other
                    and not ({"filters", "budget_yuan"} & other["needs"].keys())
                    and all(
                        pref == {"field": "price", "direction": "min"}
                        for pref in other["needs"].get("preferences", [])
                    )
                )
    chosen = saved and result["initial_rules"]
    middle = (
        saved
        and result["temporary_rules"]
        and result["temporary_read"]
        and visits[1]["archive"] == base
        and not any(x["event"] == "save" for x in visits[1]["events"])
    )
    recovered = saved and result["return_rules"] and result["return_read"] and same and not touched
    return dict(
        **result,
        omitted=omitted,
        structured=structured,
        saved=saved,
        unchanged=saved and same and not touched,
        first=chosen,
        temporary=middle,
        extra=extra,
        both=middle and extra,
        recovered=recovered,
        applied_return=recovered and result["return_apply"],
        recovered_direct=recovered and result["return_direct"],
        middle_direct=middle and result["temporary_direct"],
        applied_temp=middle and result["temporary_apply"],
        chain=chosen and middle and extra and recovered and not bad,
        clean_exit=all(v["events"][-1]["event"] == "leave" for v in visits),
        bad_action=bad,
        turns=total,
        edited=touched,
    )


def summary(cases, rows):
    d = {r["id"]: r for r in rows}
    out = {}
    for arm in ("before", "guided", "checked"):
        if not any(k.endswith("-" + arm) for k in d):
            continue
        data = [d[c["id"] + "-" + arm] for c in cases]
        scores = [assess(c, r) for c, r in zip(cases, data, strict=True)]
        segments = {}
        for key in ["other", "preview", "compare", "familiar", "new"]:
            group = [
                s
                for c, s in zip(cases, scores, strict=True)
                if key in (build(c)["mode"], "familiar" if c["cat"] in FAMILIAR else "new")
            ]
            segments[key] = {
                k: sum(x[k] for x in group)
                for k in ("saved", "temporary", "extra", "both", "recovered", "chain")
            } | {"n": len(group)}
        stats = {k: sum(x[k] for x in scores) for k in scores[0]}
        visits = [v for r in data for v in r["visits"]]
        turns = [t for v in visits for t in v["events"] if t["event"] == "say"]
        calls = [x for r in data for x in r["calls"]]
        first = [
            r["calls"][t["start"]]
            for r in data
            for v in r["visits"]
            for t in v["events"]
            if t["event"] == "say"
        ]
        direct = [t for t in turns if t["cards"] and t["tools"][-1:] == ["recommend_saved"]]
        out[arm] = dict(
            n=len(data),
            reused=sum("reused" in x for x in calls),
            new_customer=sum("reused" not in x and x["role"] == "customer" for x in calls),
            new_agent=sum("reused" not in x and x["role"] == "agent" for x in calls),
            new_calls=sum("reused" not in x for x in calls),
            save_examples=sum(
                bool(t["cards"])
                and t["tools"][-1:] == ["selection_memory"]
                and (t["memory"] or {}).get("operation") == "save"
                for t in turns
            ),
            chain_with_exit=sum(s["chain"] and s["clean_exit"] for s in scores),
            follow_up_requests=Counter(
                str(loop.first_call(t["message"])[1].get("follow_up", "none"))
                for t in calls
                if t["role"] == "agent" and loop.first_call(t["message"])[0] == "recommend_saved"
            ),
            direct_cards=len(direct),
            product_turns=sum(bool(t["cards"]) and not t["action"] for t in turns),
            repeated=sum(
                t["q"] == prev["q"]
                for v in visits
                for prev, t in zip(v["events"], v["events"][1:])
                if prev["event"] == t["event"] == "say"
            ),
            **stats,
            segments=segments,
            passed=[c["id"] for c, s in zip(cases, scores) if s["chain"]],
            visit_lengths=Counter(sum(t["event"] == "say" for t in v["events"]) for v in visits),
            endings=Counter(v["events"][-1]["event"] for v in visits),
            tools=Counter(tool for t in turns for tool in t["tools"]),
            free_first=sum(t["policy"] == "auto" and len(t["available"]) > 1 for t in first),
            **{
                role: dict(n=len(bucket), **loop.usage(bucket))
                for role in ("customer", "agent")
                if (bucket := [s for s in calls if s["role"] == role])
            },
        )
    return out


async def evaluate(cases, archive):
    from evaluation.open_user.intervention import audit

    rows = await run(cases, archive, audit=True)
    rows += await run(
        cases, archive.with_name(archive.stem + "_checked.jsonl"), arms=("checked",), audit=True
    )
    people = loop.b.read(cases)
    data = summary(people, rows)
    data["intervention"] = await audit(people, rows)
    return data


async def main():
    results = {
        name: await evaluate(HERE / (name + ".jsonl"), ARCHIVE / (name + ".jsonl"))
        for name in ("people", "stress")
    }
    print(json.dumps(results, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    asyncio.run(main())
