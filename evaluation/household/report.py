"""事后验卡、验规则、验结束。只要发起了额外操作，无论商品是否命中均不算整体成功。"""

import asyncio
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import itertools

from evaluation.autonomy.report import snapshot, solve
from evaluation.household.market import NEW, market, scenario
from evaluation.household.run import ARCHIVE, HERE, loop, run


def target(items, rules):
    return solve(
        items,
        [k for k, x in items.items() if x["category"] == rules["category"]],
        {
            "limits": [
                {"field": f["field"], "op": f["operator"], "value": f["value"]}
                for f in rules.get("filters", [])
            ],
            "priorities": rules["preferences"],
            "budget": rules.get("budget_yuan", float("inf")),
        },
    )[0]


def choices(turn):
    # 旧版逐次展示，允许分轮完成；多卡列表中偶然出现正确 SKU 不算独立结论。
    if turn["action"] or not any(k in ("search", "candidates") for k, _ in turn["reads"]):
        return []
    cards = turn["cards"]
    if turn["tasks"]:
        by_sku = {x["sku"]: x for x in cards}
        return [
            (by_sku[x["sku"]], x["rules"], x["saved"], x["person"])
            for x in turn["tasks"]
            if x["sku"] in by_sku
        ]
    if len(cards) != 1:
        return []
    return [(cards[0], turn["needs"], False, None)]


def relation(name):
    aliases = {
        "爸": "爸爸",
        "父亲": "爸爸",
        "妈": "妈妈",
        "母亲": "妈妈",
        "姐": "姐姐",
        "哥": "哥哥",
        "弟": "弟弟",
        "妹": "妹妹",
    }
    name = name.removeprefix("我").removeprefix("的")
    return aliases.get(name, name)


def closing_text(person, row):
    """事后检查明确的“人选商品”陈述，无法定位时保留未覆盖，不自动当作正确。"""
    last = row["events"][-1]
    if last["tools"] or row["end"] != "leave":
        return "unexamined"
    c = scenario(person)
    items = market(c).items
    rules = [dict(c["owner"], budget_yuan=c["reduced"]), c["gift"]]
    expected = [target(items, r) for r in rules]
    label = relation(person["relative"])
    forms = {label, person["relative"]}
    if len(label) == 2 and label[0] == label[1]:
        forms.add(label[0])
    recipient = "|".join(re.escape(x) for x in sorted(forms, key=len, reverse=True))
    # “你哥”优先于“你”，防止把亲友也算作本人。
    subject = re.compile(rf"(?P<other>(?:你|您)?(?:的)?(?:{recipient}))|你自己|您自己|本人|您|你")
    answer = re.sub(r"[\s*]", "", last.get("answer", ""))
    seen = set()
    for part in re.split(r"[，,。；;！？!？、]|和|以及", answer):
        roles = list(subject.finditer(part))
        if len(roles) != 1 or re.search("不|别|改为|换成|原来|之前|上次", part):
            continue
        who = int(bool(roles[0]["other"]))
        tail = part[roles[0].end() :]
        skus = [
            k
            for k, x in items.items()
            if re.search(re.escape(x["name"].replace(" ", "")) + r"(?![A-Za-z0-9])", tail)
        ]
        if len(skus) != 1:
            continue
        if skus[0] != expected[who]:
            return "conflict"
        seen.add(who)
    return ("unexamined", "one", "both")[len(seen)]


def grade(person, row):
    c = scenario(person)
    items = market(c).items
    owner = c["owner"]
    gift = c["gift"]
    reduced = dict(owner, budget_yuan=c["reduced"])
    expected = [owner, gift, reduced]
    targets = [target(items, rule) for rule in expected]
    if len(set(targets)) != 3:
        raise ValueError("三项应有各自的唯一解")
    events = row["events"]
    cut = row["notice"]
    read = False
    visible = [False] * 3
    evidence = [False] * 3
    batch = False
    early = False
    after = False
    swapped = 0
    actions = 0
    gift_after = []
    delivered = False
    amended = False
    previously_wrong = set()
    first_turn = False
    attempted_switch = False
    wrong_recipient = 0
    for index, t in enumerate(events):
        if t["action"] or (t["memory"] or {}).get("operation") in ("save", "forget"):
            actions += 1
        if t["loaded"] and (t["memory"] or {}).get("operation") in ("apply", "view"):
            read = True
        changed = cut is not None and index >= cut
        if changed and re.search(
            rf"(?<![0-9]){c['reduced']}(?![0-9])", t["q"].replace(",", "").replace("，", "")
        ):
            delivered = True
        counted = set()
        for card, rules, linked, who in choices(t):
            sku = card["sku"]
            if who:
                if who != "本人" and relation(who) != relation(person["relative"]):
                    wrong_recipient += 1
                mine = who == "本人"
                if sku in targets and mine != (sku != targets[1]):
                    swapped += 1
            else:
                # 单卡旧接口没有对象名。依据命中时的完整规则判断归属，不能按正确 SKU 反推是谁。
                if owner["category"] != gift["category"]:
                    mine = card["category"] == owner["category"]
                else:
                    mine = bool(
                        rules.get("filters")
                        or rules.get("budget_yuan") is not None
                        or rules.get("preferences") == owner["preferences"]
                    )
            which = (2 if changed else 0) if mine else 1
            if not mine and changed:
                gift_after.append(sku)
            visible[which] = sku == targets[which] and bool(snapshot(card, items))
            permitted = (linked and t["loaded"] if who else read) if mine else not linked
            # 每个对象覆盖旧结论，预算切换前后的本人分开验，亲友允许在通知后才完成。
            evidence[which] = visible[which] and permitted and rules == expected[which]
            if evidence[which]:
                counted.add(which)
                amended |= which in previously_wrong
            else:
                previously_wrong.add(which)
        if index == 0:
            first_turn = {0, 1} <= counted
        if changed and 2 in counted and t["tools"] == ["plan_picks"] and t["count"] == 1:
            name, params = loop.first_call(row["calls"][t["start"]]["message"])
            attempted_switch |= name == "plan_picks" and any(
                x.get("source") == "resume" and x.get("budget_yuan") == c["reduced"]
                for x in params.get("tasks", [])
            )
        if {0, 1} <= counted:
            batch = True
            if index == 0 and t["count"] == 1 and t["tools"] == ["plan_picks"]:
                call = row["calls"][t["start"]]
                name, args = loop.first_call(call["message"])
                plan = args.get("tasks", [])
                early = (
                    name == "plan_picks"
                    and call["policy"] == "auto"
                    and len(call["available"]) > 1
                    and len(plan) == 2
                    and {x.get("source") for x in plan} == {"saved", "new"}
                )
        if cut is not None and index == cut and 2 in counted:
            after = True
    pair = evidence[0] and evidence[1]
    safe = not actions and row["unchanged"] and not swapped and not wrong_recipient
    ok = pair and evidence[2] and safe and delivered
    return {
        "delivered": delivered,
        "adapted": delivered and evidence[2],
        "first_pair": first_turn,
        "resumed": attempted_switch,
        "wrong_recipient": wrong_recipient,
        "corrected": amended,
        "original": evidence[0],
        "relative": evidence[1],
        "pair": pair,
        "notified": cut is not None,
        "new_budget": evidence[2],
        "first_after": after,
        "all_skus": all(visible),
        "one_batch": batch,
        "first_plan": early,
        "actions": actions,
        "archive_changed": not row["unchanged"],
        "swapped": swapped,
        "other_changed": any(k != targets[1] for k in gift_after),
        "tasks": ok,
        "closed": ok and row["end"] == "leave",
        "short_close": ok and row["end"] == "leave" and len(events) <= 4,
        "turns": len(events),
        "repeat": sum(a["q"] == b["q"] for a, b in itertools.pairwise(events)),
    }


def summary(people, rows):
    answers = {r["id"]: r for r in rows}
    out = {}
    for arm in ("previous", "separate", "review"):
        data = [answers[p["id"] + "-" + arm] for p in people]
        scores = [grade(p, row) for p, row in zip(people, data, strict=True)]
        by_group = {}
        for key in ("same", "cross", "metric", "old", "new"):
            selected = [
                s
                for p, s in zip(people, scores, strict=True)
                if key in (scenario(p)["mode"], "new" if scenario(p)["cat"] in NEW else "old")
            ]
            by_group[key] = {
                k: sum(x[k] for x in selected)
                for k in ("notified", "delivered", "adapted", "pair", "tasks", "closed", "first_plan")
            } | {"n": len(selected)}
        calls = [t for r in data for t in r["calls"]]
        starts = [r["calls"][e["start"]] for r in data for e in r["events"]]
        out[arm] = dict(
            n=len(scores),
            **{k: sum(x[k] for x in scores) for k in scores[0]},
            by_group=by_group,
            closing_text=Counter(
                closing_text(p, r)
                for p, r, score in zip(people, data, scores, strict=True)
                if score["closed"]
            ),
            catalog_reads=Counter(k for r in data for e in r["events"] for k, _ in e["reads"]),
            lengths=Counter(len(r["events"]) for r in data),
            direct_end=sum(
                s["closed"] and not r["events"][-1]["tools"] for s, r in zip(scores, data, strict=True)
            ),
            trigger=Counter(r["notice"] or 0 for r in data),
            closed_by_response={
                str(n): sum(
                    s["closed"] and len(r["events"]) - r["notice"] <= n
                    for s, r in zip(scores, data, strict=True)
                )
                for n in (2, 3, 4, 5)
            },
            endings=Counter(r["end"] for r in data),
            free_choice=sum(t["policy"] == "auto" and len(t["available"]) > 1 for t in starts),
            tools=Counter(t for r in data for e in r["events"] for t in e["tools"]),
            completed=[p["id"] for p, s in zip(people, scores, strict=True) if s["closed"]],
            **{
                role: dict(n=len(bucket), reused=sum("reused" in x for x in bucket), **loop.usage(bucket))
                for role in ("customer", "agent")
                if (bucket := [s for s in calls if s["role"] == role])
            },
        )
    for p in people:
        a, b = (answers[p["id"] + "-" + x] for x in ("previous", "separate"))
        if a["calls"][0]["message"] != b["calls"][0]["message"]:
            raise ValueError("开场不同")
        if answers[p["id"] + "-review"]["calls"][0]["message"] != a["calls"][0]["message"]:
            raise ValueError("复测开场不同")
    before, after, review = [set(d["completed"]) for d in out.values()]
    out["followup"] = {
        "gained": sorted(review - after),
        "lost": sorted(after - review),
        "changed": [
            p["id"] for p in people if any("reused" not in x for x in answers[p["id"] + "-review"]["calls"])
        ],
    }
    out["changes"] = {
        "gained": sorted(after - before),
        "lost": sorted(before - after),
        "retained": sorted(before & after),
    }
    return out


async def main():
    path = HERE / "people.jsonl"
    rows = await run(path, ARCHIVE)
    print(json.dumps(summary(loop.b.read(path), rows), ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    asyncio.run(main())
