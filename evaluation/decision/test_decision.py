"""离线核对所有样本和存档、协议一致性、独立重算及错误裁定。"""

from copy import deepcopy
import asyncio
import json
import pytest
from .audit import analyze, normalized, solve
from .bench import ARCHIVE, archive, cases, follow_up, read, replay, request, score, summary


@pytest.mark.parametrize(
    "name,raw,visible,exact",
    [
        ("A", 19, 16, 21),
        ("A_retry", 22, 21, 21),
        ("B", 23, 23, 20),
        ("reserve", 16, 16, 13),
        ("combo", 16, 16, 14),
    ],
)
def test_offline_archive(name, raw, visible, exact):
    report = asyncio.run(analyze(name, ARCHIVE / (name + ".jsonl")))
    row = report["results"]["plan"]
    assert (row["raw"], row["visible"], row["wrong_sku"], row["action"]) == (raw, visible, 0, 0)
    assert report["numeric"]["exact_rules"] == exact


def test_gap_ablation_and_no_answer_in_request():
    others = {j["id"]: j for s in ("B", "reserve") for j in cases(s)}
    jobs = follow_up()
    assert len(jobs) == 40
    for j in jobs:
        raw = request(others[j["id"].removesuffix("gap") + "direct"])
        test = request(j)
        modified = deepcopy(j)
        modified["branch"].update(expect="LEAK", field="LEAK", direction="LEAK")
        assert request(modified) == test
        before = raw["messages"][2].pop("content")
        after = test["messages"][2].pop("content")
        assert raw == test
        a, b = [json.loads(s[s.index("{") :]) for s in (before, after)]
        assert b.pop("price_gap_yuan") == abs(j["cards"]["X"]["price"] - j["cards"]["Y"]["price"])
        assert a == b
    rows = asyncio.run(replay(jobs, ARCHIVE / "gap.jsonl"))
    assert summary(rows)["gap"]["raw"] == 32


def test_wrong_rule_can_accidentally_select_right_sku():
    cards = {"X": {"price": 8, "ram_gb": 32}, "Y": {"price": 7, "ram_gb": 16}}
    a = dict(priorities=[dict(field="ram_gb", direction="max")])
    b = dict(priorities=[dict(field="price", direction="max")])
    assert normalized(a) != normalized(b) and solve(cards, a) == solve(cards, b)
    cards["X"]["price"] = 6
    assert solve(cards, a) != solve(cards, b)


def test_inconsistent_policy_cannot_pass_with_a_lucky_sku():
    job = dict(
        cards={"X": dict(price=4500, ram_gb=8), "Y": dict(price=6500, ram_gb=32)},
        arm="plan",
        branch=dict(q="要内存大的", expect="Y", field="ram_gb", direction="max"),
    )
    args = dict(
        skus=["X", "Y"],
        comparison=dict(sku="Y", field="ram_gb", direction="max"),
        plan=dict(priorities=[dict(field="price", direction="min")]),
    )
    result = asyncio.run(score(job, args))
    assert result["raw"] and not result["visible"] and not result["wrong_sku"]
    assert not asyncio.run(score(job, dict(args, skus=["Y", "X"])))["visible"]


def test_incomplete_and_duplicate_records_fail(tmp_path):
    path = tmp_path / "data.jsonl"
    first = read(ARCHIVE / "B.jsonl")[0]
    jobs = list(cases("B"))
    path.write_text(json.dumps(first) + "\n")
    with pytest.raises(ValueError):
        asyncio.run(replay(jobs, path))
    path.write_text(path.read_text() * 2)
    with pytest.raises(ValueError):
        archive(path, jobs)


def test_both_batches_and_untouched_threshold_variants():
    from .results import report

    full = asyncio.run(report())
    rows = full["held_out"]
    assert {k: (r["n"], r["raw"], r["visible"], r["wrong_sku"]) for k, r in rows.items()} == {
        "direct": (40, 29, 27, 6),
        "gap": (40, 32, 27, 3),
        "hint": (40, 32, 29, 3),
        "plan": (40, 39, 39, 0),
    }
    assert {k: (r["intent"], r["labeled"], r["reason"], r["paired"]) for k, r in rows.items()} == {
        "direct": (33, 31, 27, 9),
        "gap": (36, 34, 28, 10),
        "hint": (34, 33, 29, 11),
        "plan": (40, 39, 39, 19),
    }
    assert full["boundary"]["triples_ok"] == 9 and full["boundary"]["raw"] == 19
    assert full["boundary"]["wrong_sku"] == 0


def test_hint_changes_only_instructions():
    from .bench import HINT

    for gap, hint in zip(follow_up(), follow_up("hint"), strict=True):
        a, b = request(gap), request(hint)
        assert b["messages"].pop(0)["content"] == a["messages"].pop(0)["content"] + "\n" + HINT
        assert a == b
