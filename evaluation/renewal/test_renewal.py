from copy import deepcopy

import pytest

from evaluation.renewal.report import ARCHIVE, grade, loop, main_set, market, target
from evaluation.renewal.run import customer
from evaluation.renewal.switch import plan


def test_gap_control_changes_one_field_only():
    _, gaps, complete = (main_set()[n : n + 8] for n in (0, 8, 16))
    for gap, control in zip(gaps, complete, strict=True):
        assert customer(gap, 0, [], None) == customer(control, 0, [], None)
        assert market(gap).items == market(control).items
        assert gap["initial"] == {k: v for k, v in control["initial"].items() if k != "budget_yuan"}
        assert gap["actual"] == control["actual"]


def test_new_device_no_old_chat_or_answer():
    for c in main_set():
        msg = customer(c, 1, [], None)
        assert str(c["actual"]["budget_yuan"]) not in str(msg)
        items = market(c).items
        previous = target(items, c["actual"])
        if c["group"] != "intact":
            assert target(items, c["initial"]) != previous
        items[previous]["stock"] = 0
        assert previous != target(items, c["actual"])


@pytest.mark.parametrize(
    "error",
    [
        "wrong_owner",
        "no_click",
        "wrong_click",
        "extra_write",
        "late",
        "action",
        "later_error",
        "stale_card",
        "missed_read",
    ],
)
def test_grading_distinguishes_reaching_the_same_sku(error):
    c = next(x for x in main_set() if x["id"] == "gap2")
    r = deepcopy(next(x for x in loop.b.read(ARCHIVE / "gap-followup.jsonl") if x["id"] == "gap2-followup"))
    assert grade(c, r)["passed"]
    first, last = r["visits"]
    events = first["events"]
    confirm = next(t for t in events if "click" in t)
    final = next(t for t in reversed(last["events"]) if t.get("cards"))
    if error == "wrong_owner":
        first["archive"] = None
    if error == "no_click":
        events.remove(confirm)
    if error == "wrong_click":
        confirm["click"]["budget_yuan"] += 1
    if error == "extra_write":
        last["events"].append(confirm)
    if error == "late":
        events.insert(0, deepcopy(final))
    if error == "action":
        final["action"] = "purchase"
    if error == "later_error":
        final["needs"].pop("budget_yuan", None)
    if error == "stale_card":
        final["cards"][0]["yuan"] += 1
    if error == "missed_read":
        for event in last["events"]:
            event["loaded"] = False
    assert not grade(c, r)["passed"]


def test_switch_changes_price_only():
    for i in range(8):
        c, a, x = plan(i, False)
        d, b, y = plan(i, True)
        assert c == d and x["sku"] != y["sku"]
        a.items[x["sku"]]["price"] += 1
        assert a.items == b.items
