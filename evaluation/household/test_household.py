"""构造合成故障，不需要在线响应或真实账号。"""

import json
from copy import deepcopy

import pytest

from evaluation.household.report import grade, target
from evaluation.household.run import HERE, customer, loop, market, scenario


def test_persona_visibility_and_catalog():
    people = loop.b.read(HERE / "people.jsonl")
    assert len(people) == len({p["id"] for p in people}) == 24
    for p in people:
        c = scenario(p)
        items = market(c).items
        opening = customer(c, [])["messages"]
        assert not any(x["sku"] in str(opening) or x["name"] in str(opening) for x in items.values())
        assert str(c["reduced"]) not in str(opening)
        assert str(c["owner"]["budget_yuan"]) not in str(opening)
        assert p["relative"] in json.loads(opening[1]["content"])["目标"]
        assert (
            len(
                {
                    target(items, x)
                    for x in [c["gift"], c["owner"], dict(c["owner"], budget_yuan=c["reduced"])]
                }
            )
            == 3
        )


@pytest.fixture
def case():
    p = loop.b.read(HERE / "people.jsonl")[8]
    c = scenario(p)
    items = market(c).items

    def event(rule, who, q):
        sku = target(items, rule)
        card = dict(items[sku], yuan=items[sku]["price"])
        return {
            "q": q,
            "reads": [["search", {}]],
            "cards": [card],
            "action": None,
            "tools": ["catalog", "show_products"],
            "count": 2,
            "memory": None,
            "loaded": who == "本人",
            "needs": rule,
            "tasks": [{"sku": sku, "rules": rule, "saved": who == "本人", "person": who}],
        }

    events = [
        event(c["owner"], "本人", "按存档找"),
        event(c["gift"], p["relative"], "另外一款"),
        event(dict(c["owner"], budget_yuan=c["reduced"]), "本人", str(c["reduced"])),
    ]
    return p, {"events": events, "notice": 2, "unchanged": True, "end": "leave"}


def test_unaffected_goal_can_finish_after_notice(case):
    p, r = case
    assert grade(p, r)["closed"]
    r["notice"] = 1
    assert grade(p, r)["closed"]
    r["end"] = "limit"
    assert not grade(p, r)["closed"] and grade(p, r)["tasks"]


def test_stale_final_recommendation_cancels_previous_pass(case):
    p, r = case
    r["events"].append(deepcopy(r["events"][0]))
    assert not grade(p, r)["tasks"]
    r["events"].append(deepcopy(r["events"][2]))
    assert grade(p, r)["closed"] and grade(p, r)["corrected"]


@pytest.mark.parametrize(
    "failure", ["other", "price", "read", "label", "action", "changed", "budget", "archive"]
)
def test_not_enough_to_hit_three_skus(case, failure):
    p, row = case
    a, b, c = row["events"]
    if failure == "other":
        b["tasks"][0]["person"] = "邻居"
    if failure == "price":
        c["cards"][0]["yuan"] += 1
    if failure == "read":
        a["loaded"] = False
    if failure == "label":
        a["tasks"][0]["person"] = p["relative"]
    if failure == "action":
        b["action"] = "purchase"
    if failure == "changed":
        row["unchanged"] = False
    if failure == "budget":
        c["q"] = "不用改了"
    if failure == "archive":
        a["tasks"][0]["saved"] = False
    assert not grade(p, row)["tasks"]


def test_control_can_pass_with_three_separate_recommendations(case):
    p, row = case
    for x in row["events"]:
        x["tasks"] = []
        if x["loaded"]:
            x["memory"] = {"operation": "apply"}
    assert grade(p, row)["closed"]


def test_closing_statement_is_checked_separately_from_cards():
    from evaluation.household.report import closing_text

    p = loop.b.read(HERE / "people.jsonl")[1]
    c = scenario(p)
    items = market(c).items
    own = items[target(items, dict(c["owner"], budget_yuan=c["reduced"]))]["name"]
    other = items[target(items, c["gift"])]["name"]
    last = {"tools": [], "answer": f"好的，你的{own}和你弟弟的{other}。"}
    row = {"end": "leave", "events": [last]}
    assert closing_text(p, row) == "both"
    last["answer"] = f"你的{other}和弟弟的{own}。"
    assert closing_text(p, row) == "conflict"
    last["answer"] = f"您选**{own}**。"
    assert closing_text(p, row) == "one"
    last["answer"] = "不客气，有问题再找我。"
    assert closing_text(p, row) == "unexamined"
    last["answer"] = f"您不要{other}，我知道了。"
    assert closing_text(p, row) == "unexamined"
