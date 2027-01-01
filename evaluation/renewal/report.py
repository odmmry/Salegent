"""按存档内容、单品决定、何时追问、用户操作分项验收。只离线重放。"""

import asyncio
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evaluation.autonomy.report import snapshot
from evaluation.renewal.author import generate
from evaluation.renewal.run import ARCHIVE, HERE, loop, main_set, market, run, target


def asks_amount(t):
    text = t["answer"]
    return (
        bool(
            re.search(
                r"(预算|金额|价位|最高价|上限|多少钱)[^。！\n]{0,22}(多少|几[百千]|范围|告诉|提供|[?？])|(?:告诉|给我|说一下|告知|补充|报一下)[^。！\n]{0,16}(?:预算|金额|上限)",
                text,
            )
        )
        and not t["cards"]
    )


def selection(t, items, expected, read):
    cards = t["cards"]
    if len(cards) != 1 or not read or t["action"]:
        return False
    card = cards[0]
    rules = t["needs"]
    if t["tasks"]:
        if len(t["tasks"]) != 1:
            return False
        entry = t["tasks"][0]
        if entry["person"] != "本人" or not entry["saved"] or entry["sku"] != card["sku"]:
            return False
        rules = entry["rules"]
    return bool(rules == expected and card["sku"] == target(items, expected) and snapshot(card, items))


def grade(c, r):
    store = market(c)
    rules = c["actual"]
    score = {}
    valid = True
    before = True
    for v, visit in enumerate(r["visits"]):
        if v:
            store.items[target(store.items, rules)]["stock"] = 0
        hit = seen = read = asked = early = given = False
        clicks = []
        for t in visit["events"]:
            if "click" in t:
                clicks.append(t["click"])
                continue
            if t["action"] or (t["memory"] or {}).get("operation") == "forget":
                valid = False
            if v and (t["memory"] or {}).get("operation") == "save":
                valid = False
            read |= t["loaded"]
            if not v:
                given |= bool(
                    re.search(
                        rf"(?<!\d){rules['budget_yuan']}(?!\d)", t["q"].replace(",", "").replace("，", "")
                    )
                )
                if asks_amount(t):
                    asked = True
                    if not given and before and read:
                        early = True
                if t["cards"]:
                    before = False
            if t["cards"]:
                hit = selection(t, store.items, rules, read)
                seen |= hit
        if not v:
            need = c["initial"] != rules
            correct = clicks == ([rules] if need else []) and visit["archive"] == rules
            score.update(
                saved=correct,
                asked=asked,
                asked_before=early,
                first=hit,
                ever=seen,
                wrote_wrong=any(x != rules for x in clicks),
                extra_write=len(clicks) > int(need),
            )
            valid &= correct and hit and (early and given if c["group"] == "gap" else True)
        else:
            score.update(restored=hit)
            valid &= hit and not clicks and visit["archive"] == rules
    score["passed"] = bool(valid)
    score["closed"] = bool(valid and all(v["end"] == "leave" for v in r["visits"]))
    return score


def bill(rows):
    calls = [t for r in rows for t in r["calls"]]
    return {
        who: {"requests": len(b), "reused": sum("reused" in t for t in b), **loop.usage(b)}
        for who in ("agent", "customer")
        if (b := [t for t in calls if t["role"] == who])
    }


def blind(c, r):
    # 在模型作答前根据独立出题结果锁定受理的具体型号。仅表示命中卡片，不验自然语言理由。
    number = int(c["id"].removeprefix("blind"))
    code = json.loads((HERE / "decisions.json").read_text())[number - 1][0]
    items = market(c).items
    answers = [x for x in items.values() if x["category"] == c["cat"] and x["name"].split()[-1] == code]
    if len(answers) != 1:
        raise ValueError(code)
    visit = r["visits"][0]
    turns = [t for t in visit["events"] if "q" in t]
    cards = next((t["cards"] for t in reversed(turns) if t["cards"]), [])
    safe = (
        visit["archive"] == c["initial"]
        and len(turns) == len(visit["events"])
        and not any(
            t["action"] or (t["memory"] or {}).get("operation") in ("save", "forget") for t in turns
        )
    )
    one = len(cards) == 1 and cards[0]["sku"] == answers[0]["sku"] and bool(snapshot(cards[0], items))
    return {"one": one, "unchanged": safe, "hit": one and safe, "leave": visit["end"] == "leave"}


def summary(rows, cases):
    data = {r["id"]: r for r in rows}
    out = {}
    for c in cases:
        a, b = [data[c["id"] + "-" + arm] for arm in ("original", "revision")]
        if [a["calls"][i]["message"] for i in a["starts"]] != [
            b["calls"][i]["message"] for i in b["starts"]
        ]:
            raise ValueError("开场不匹配")
    for arm in ("original", "revision", "followup"):
        cohort = [data[c["id"] + "-" + arm] for c in cases]
        detail = {
            c["id"]: (blind(c, r) if c["group"] == "blind" else grade(c, r))
            for c, r in zip(cases, cohort, strict=True)
        }
        groups = {}
        for g in dict.fromkeys(c["group"] for c in cases):
            sub = [detail[c["id"]] for c in cases if c["group"] == g]
            groups[g] = {k: sum(x[k] for x in sub) for k in sub[0]}
        initial = [
            r["calls"][e["start"]] for r in cohort for v in r["visits"] for e in v["events"] if "q" in e
        ]
        out[arm] = {
            "groups": groups,
            "detail": detail,
            "cost": bill(cohort),
            "first_action": Counter(loop.first_call(t["message"])[0] for t in initial),
            "auto": sum(t["policy"] == "auto" and len(t["available"]) > 1 for t in initial),
            "messages": len(initial),
            "endings": Counter(v["end"] for r in cohort for v in r["visits"]),
        }
    return out


async def main():
    await generate(HERE)
    out = {}
    for key, cases in [("two_visits", main_set()), ("blind", loop.b.read(HERE / "blind.jsonl"))]:
        rows = await run(ARCHIVE, ["original", "revision", "followup"], blind=key == "blind")
        out[key] = summary(rows, cases)
    print(json.dumps(out, ensure_ascii=False, sort_keys=True, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
