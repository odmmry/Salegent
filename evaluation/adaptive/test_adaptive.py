from copy import deepcopy
import json
import pytest

from evaluation.adaptive.run import HERE, ARCHIVE, loop
from evaluation.adaptive.report import asks_for_product, check, covers, expected
from evaluation.adaptive.users import next_turn, cases
from evaluation.adaptive.isolation import tasks, execute, payload


@pytest.mark.parametrize("split,count", [("final", 32), ("transfer", 16)])
def test_scenarios_have_distinct_openings_and_switch_winners(split, count):
    samples = cases(loop.b.read(HERE / (split + ".jsonl")), count)
    assert len({p["sku"] for c in samples for p in c["products"]}) == count * 6
    for c in samples:
        items = {x["sku"]: dict(x) for x in c["products"]}
        winner = expected(c, items)
        for key, value in [("stock", 0), ("price", max(x["price"] for x in items.values()) + 17)]:
            fresh = deepcopy(items)
            fresh[winner][key] = value
            assert expected(c, fresh) != winner


def sample():
    c = loop.b.read(HERE / "final.jsonl")[0]
    row = next(r for r in loop.b.read(ARCHIVE / "final.jsonl") if r["id"] == c["id"] + "-plan")
    return c, row


def test_simulation_modifies_the_actual_offer_even_if_wrong():
    c, row = sample()
    turns = row["turns"][:4]
    winner = turns[-1]["cards"][0]["sku"]
    wrong = next(x["sku"] for x in c["products"] if x["sku"] != winner)
    turns[-1]["cards"][0]["sku"] = wrong
    changes = next_turn(c, turns)["changes"]
    assert set(changes) == {wrong} and winner not in changes
    turns[-1]["cards"] = []
    assert not next_turn(c, turns)["changes"]


def test_price_and_stock_evidence_and_final_target_must_match():
    c, row = sample()
    assert all(x["ok"] for x in check(c, row))
    row["turns"][2]["refs"] = []
    row["turns"][3]["cards"][0]["stock"] += 1
    row["turns"][5]["preview"] = []
    graded = check(c, row)
    assert all(not graded[k]["ok"] for k in (2, 3, 5))
    assert graded[-1]["bad_preview"] and not graded[-1]["confirm_expected"]


def test_branch_follows_the_observed_answer_and_does_not_erase_earlier_errors():
    c, row = sample()
    assert c["mode"] == "ask"
    turns = row["turns"]
    turns[1]["answer"] = "你想送到哪个城市？"
    assert not asks_for_product(turns[1])
    assert not check(c, row)[1]["ok"]
    turns[1]["answer"] = "要先比较续航吗？"
    assert next_turn(c, turns[:2])["branch"] == "repair"
    turns[1]["answer"] = "你想买哪一款？"
    assert next_turn(c, turns[:2])["branch"] == "inspect"
    turns[0]["cards"] = []
    assert next_turn(c, turns[:1])["branch"] == "retry"


def test_filtered_brand_cannot_pass_just_by_returning_winner():
    c, row = sample()
    goods = {x["sku"]: x for x in c["products"]}
    winner = expected(c, goods)
    query = dict(category=c["cat"], brand=goods[winner]["brand"])
    assert not covers(c, goods, [query])
    row["turns"][3]["reads"] = [["candidates", query]]
    assert not check(c, row)[3]["ok"]


def test_same_catalog_for_both_model_prompts_and_no_catalog_for_rules():
    jobs = list(tasks())
    assert len(jobs) == 288
    for n in range(0, len(jobs), 3):
        by_mode = {j["mode"]: j for j in jobs[n : n + 3]}
        raw = {key: json.loads(payload(j)["messages"][-1]["content"]) for key, j in by_mode.items()}
        assert raw["direct"] == raw["staged"]
        products = raw["direct"].pop("products")
        assert raw["direct"] == raw["rules"] and "target" not in raw["rules"]
        items = {p["sku"]: p for p in products}
        assert not any(k in str(payload(by_mode["rules"])) for k in items)
        assert execute(by_mode["rules"]["target"], items) is not None
        assert execute({"sku": products[0]["sku"]}, items) is None
