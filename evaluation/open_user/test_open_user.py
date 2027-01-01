"""判分负例、模型视野与数据隔离。"""

import asyncio
import json

import pytest

from evaluation.open_user.report import (
    HERE,
    build,
    exact,
    loop,
    market,
    mutate,
    source,
    target,
)
from evaluation.open_user.run import Trace, actor_input, run, ui


@pytest.mark.parametrize("name,n", [("people", 24), ("stress", 8)])
def test_catalog_is_not_an_answer_sheet(name, n):
    records = loop.b.read(HERE / (name + ".jsonl"))
    assert len(records) == len({p["id"] for p in records}) == n
    assert len({p["cat"] for p in records}) == 8
    for p in records:
        c = build(p)
        store = market(c)
        budget = c["rules"]["budget_yuan"]
        a = target(c, store.items, budget)
        b = target(c, store.items, c["temp"])
        assert len({x["price"] for x in c["products"]}) == len(c["products"])
        assert a in mutate(c, store)
        d = target(c, store.items, budget)
        assert len({a, b, d}) == 3
        assert c["side_cat"] != c["cat"]
        for i in range(3):
            body = actor_input(c, i, [])
            content = json.loads(body["messages"][1]["content"])
            assert set(content) == {"persona", "style", "goal", "screen", "buttons"}
            assert content["screen"] == [] and content["buttons"] == ["离开"]
            assert not any(x["sku"] in str(content) for x in c["products"])
            assert not any(x["name"] in str(content) for x in c["products"])
            if i:
                assert str(budget) not in content["goal"]
                assert c["requirements"] not in content["goal"] and "preferences" not in str(content)
            if i == 2:
                assert str(c["temp"]) not in content["goal"]


def test_actor_does_not_receive_private_state():
    card = {"sku": "private", "name": "example", "yuan": 1, "stock": 1, "specs": {}}
    visible = ui(
        {
            "answer": "hello",
            "action": None,
            "memory": None,
            "cards": [card],
            "needs": {"budget_yuan": 777},
            "read_plan": True,
            "tools": ["secret"],
            "reads": ["secret"],
        }
    )
    assert visible == {
        "reply": "hello",
        "products": [{"name": "example", "yuan": 1, "stock": 1, "specs": {}}],
    }


def test_save_check_and_post_hoc_read_do_not_establish_provenance():
    card = {"memory": None, "read_plan": False, "tools": ["catalog", "show_products"]}
    view = {
        "memory": {"operation": "view", "conditions": {}},
        "read_plan": True,
        "tools": ["selection_memory"],
    }
    save = dict(view, memory={"operation": "save", "conditions": {}})
    assert source([card, view], card, {}) == (False, False)
    assert source([save, card], card, {}) == (False, False)
    assert source([view, card], card, {}) == (True, False)
    assert source([view, card], card, {"category": "a"}) == (False, False)
    restore = dict(view, tools=["recommend_saved"])
    assert source([restore], restore, {}) == (True, True)


def test_correct_sku_still_needs_fresh_evidence_and_must_be_last():
    x = {"sku": "one", "category": "x", "name": "one", "brand": "b", "stock": 6, "specs": {}}
    store = {"one": dict(x, price=123)}
    t = {"action": None, "cards": [dict(x, yuan=123)], "reads": [["search", {}]]}
    assert exact([t], store, "x", "one") == t
    for bad in (dict(t, reads=[]), dict(t, cards=t["cards"] * 2), dict(t, cards=[dict(x, yuan=1)])):
        assert not exact([t, bad], store, "x", "one")


def test_replay_checks_request_hash_before_delivery(tmp_path):
    with pytest.raises(ValueError, match="输入变化"):
        asyncio.run(Trace({"id": "bad", "calls": [{}]}, None).send({}, "customer"))
    with pytest.raises(ValueError, match="归档不完整"):
        asyncio.run(run(HERE / "people.jsonl", tmp_path / "missing.jsonl"))


def test_second_attempt_is_not_a_successful_first_action():
    from evaluation.open_user.report import routing

    arguments = json.dumps({"reference": "按存档"})
    call = {"function": {"name": "recommend_saved", "arguments": arguments}}
    request = {
        "message": {"tool_calls": [call]},
        "policy": "auto",
        "available": ["catalog", "recommend_saved"],
    }
    row = {"calls": [request]}
    turn = {
        "start": 0,
        "tools": ["recommend_saved"],
        "q": "按存档找",
        "count": 1,
        "read_plan": True,
        "memory": {"operation": "apply"},
        "needs": {"budget_yuan": 60},
    }
    assert routing(row, turn, turn["needs"], True)
    assert not routing(row, dict(turn, count=2), turn["needs"], True)


def test_checked_cache_only_reuses_equal_payloads():
    item = {"role": "customer", "input": loop.api.digest({"ask": 1}), "message": {"content": "ok"}}
    trial = Trace(None, None, [item])
    assert asyncio.run(trial.send({"ask": 1}, "customer")) == item["message"]
    assert trial.calls[0]["reused"] == 0 and "reused" not in item
    with pytest.raises(ValueError, match="缓存索引"):
        asyncio.run(
            Trace({"calls": trial.calls}, None, [dict(item, message={})]).send({"ask": 1}, "customer")
        )


def test_cancellation_is_not_a_valid_preview():
    from evaluation.open_user.report import requests_preview

    assert not requests_preview("算了，取消刚才的加购预览")
    assert not requests_preview("不用给我确认卡")
    assert not requests_preview("海风 W566")
    assert requests_preview("给我看看确认卡，别真加购物车。")
