"""使用开发集做判分器测试。绝不读取模型密钥或发送请求。"""
import asyncio
from copy import deepcopy
import json
import pytest

from .experiment import digest, dump, expectation, load, requests, score, summarize


def test_dev_oracle_and_reversed_choices():
    async def check():
        for job in requests("dev"):
            labels = expectation(job["expected"])
            args = dict(skus=list(job["rows"]), **labels)
            valid = await score(job, args)
            assert valid["raw"] and valid["final"]
            other = deepcopy(args)
            if "comparison" in other:
                reason = other["comparison"]
                reason["sku"] = "Y" if reason["sku"] == "X" else "X"
            else:
                other["unknown"] = []
            wrong = await score(job, other)
            assert not wrong["raw"] and not wrong["final"]
            assert not (await score(job, dict(args, skus=args["skus"][::-1])))["final"]
    asyncio.run(check())


def test_equal_inputs_and_no_labels():
    jobs = list(requests("dev"))
    for j, k in zip(jobs[::2], jobs[1::2]):
        left, right = sorted([j, k], key=lambda x: x["arm"])
        a = json.loads(left["messages"][2]["content"].split("。",1)[1])
        b = json.loads(right["messages"][2]["content"].split("。",1)[1])
        for field in a["fields"]:
            for sku in a["order"]:
                assert a["values"][sku][field] == b["values"][field][sku]
        assert left["messages"][-1] == right["messages"][-1]
        assert left["messages"][:2] == right["messages"][:2]
        assert a.keys() == b.keys() == {"source","order","fields","values"}


def test_reject_repeated_and_changed_input(tmp_path):
    path = tmp_path/"raw.jsonl"
    good = dict(id="01-1-A",protocol=digest("dev"))
    for rows in [[good,good],[dict(good,protocol="changed")]]:
        path.write_text("\n".join(dump(r) for r in rows))
        with pytest.raises(ValueError):
            load(path,"dev")


def test_not_both_if_one_branch_fails():
    rows = [dict(id=job["id"],arm=job["arm"],raw=True,order_ok=True,decision_ok=True,final=job["id"] != "01-2-B",ms=1,tokens=2)
            for job in requests("dev")]
    summary = summarize(rows)
    assert summary["A"]["both"] == 12
    assert summary["B"]["both"] == 11 and summary["B"]["correct_raw_lost"] == 1


def test_replay_both_archived_protocols():
    from .experiment import ARCHIVE, replay

    for first, path, order, passed in [
        (True, "first.jsonl", (15, 16), (13, 13)),
        (False, "holdout.jsonl", (24, 24), (19, 20)),
    ]:
        rows = asyncio.run(replay(ARCHIVE / path, "holdout", first))
        stats = summarize(rows)
        assert tuple(stats[k]["order_ok"] for k in "AB") == order
        assert tuple(stats[k]["final"] for k in "AB") == passed


def test_selected_recommendations_follow_sku_or_abstain():
    from .stress import evaluate
    report = asyncio.run(evaluate())
    assert report["eligible"] == 33
    assert report["passed"] == dict(original=33, reorder=33, reverse=33, tie=33, wrong_sku=33)
    assert not report["failures"]


def test_independent_visible_check_uses_the_card_line_not_a_global_substring():
    from .visible import inspect_text
    rows = {"X": dict(price=6500, ram_gb=16), "Y": dict(price=6500, ram_gb=32)}
    target = ("Y", "ram_gb", "max")
    cards = "电脑X，价格 6,500.00元，内存 16GB。\n电脑Y，内存 32GB。"
    assert inspect_text(rows, target, cards)["advice"] == "absent"
    assert inspect_text(rows, target, cards + "\n建议选第一款。")["advice"] == "wrong"
    assert inspect_text(rows, target, cards + "\n建议选第二款。")["advice"] == "correct"
    assert inspect_text(rows, target, cards.replace("16GB", "32GB"))["cards"] == "wrong_value"
    assert inspect_text(rows, target, cards.replace("，内存 16GB", ""))["evidence"] == "incomplete"
    assert inspect_text(rows, "续航", cards + "\n商品目录无法核实续航。")["gap"] == "stated"
