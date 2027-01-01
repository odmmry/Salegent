"""离线验证评测口径，不向供应商发送请求。"""

import asyncio
from copy import deepcopy
import json

import pytest

from evaluation.efficiency import cost, dialogue as d, production as p, report


def test_pair_uses_only_identical_requests():
    jobs = p.inputs("replica")
    job = jobs[0]
    assert cost.payload(dict(job, mode="adaptive")) == cost.payload(dict(job, mode="full"))
    changed = deepcopy(job)
    changed["branch"].update(expect="ANSWER_CANARY", field="FIELD_CANARY")
    assert cost.payload(changed) == cost.payload(job)
    rows = asyncio.run(p.run("replica", cost.ARCHIVE / "replica.paired.jsonl"))
    assert rows["shared"] == 10
    for arm in ("adaptive", "full"):
        assert rows[arm]["raw"] == 15 and rows[arm]["n"] == 16
        assert rows[arm]["misses"] == ["U01-1-plan"]
        assert rows[arm]["rule_misses"] == ["U01-2-plan"]


def test_release_does_not_mask_item_loss():
    result = asyncio.run(p.run("original", cost.ARCHIVE / "original.paired.jsonl"))
    assert result["lost"]["raw"] == ["R03-1-plan"]
    assert result["release"]["shared"] == 16
    assert all(not items for items in result["release"]["lost"].values())


def test_rule_change_rejected_even_if_choice_does_not_change():
    job = d.jobs("confirm", ["compact"])[0]
    ref = cost.b.read(d.HERE / "confirm.rules.jsonl")[0]
    job["rules"] = ref["branches"]
    row = next(x for x in cost.b.read(cost.ARCHIVE / "confirm.turns.jsonl") if x["id"] == job["id"])
    assert d.inspect_rules(job, row) == [True, True]
    step = row["turns"][1]["steps"][-1]
    fn = step["message"]["tool_calls"][0]["function"]
    args = json.loads(fn["arguments"])
    args["plan"]["limits"][0]["value"] += 1
    fn["arguments"] = json.dumps(args)
    assert d.reason(d.conclusion(step), job["case"]["turns"][1])
    assert d.inspect_rules(job, row) == [False, True]


def test_replay_rejects_tamper_and_duplicates(tmp_path):
    path = tmp_path / "broken.jsonl"
    records = cost.b.read(cost.ARCHIVE / "confirm.turns.jsonl")
    records[0]["turns"][0]["steps"][0]["input"] = "changed"

    def write(items):
        path.write_text("".join(cost.b.dump(r) + "\n" for r in items))

    for rows, msg in ((records[:-1], "不完整"), (records + [records[0]], "重复"), (records, "请求变化")):
        write(rows)
        with pytest.raises(ValueError, match=msg):
            asyncio.run(d.run("confirm", path))


def test_repeated_samples_are_not_new_dialogues():
    results = [
        asyncio.run(d.run(key, cost.ARCHIVE / (key + ".turns.jsonl"))) for key in ("confirm", "repeat")
    ]
    results[0].update(asyncio.run(d.run("confirm", cost.ARCHIVE / "confirm.route.jsonl", arms=("route",))))
    for result in results:
        assert result["compact"]["dialogues"] == 8
        assert result["compact"]["strict_dialogues"] == 8
    pooled = report.pooled(*results)
    assert pooled["compact"]["first_with_rules"] == 31
    assert pooled["compact"]["strict"] == 32
    assert pooled["compact"]["calls"] == 79
    assert pooled["compact"]["usage"]["total_tokens"] == 370104
    assert pooled["route"]["estimated_cny"] < pooled["compact"]["estimated_cny"]


def test_bad_usage_is_not_free():
    with pytest.raises(ValueError, match="Token"):
        cost.usage([dict(usage=dict(prompt_tokens=1, completion_tokens=2, total_tokens=2))])
    with pytest.raises(ValueError, match="缓存"):
        report.estimate(dict(prompt_tokens=1, prompt_cache_hit_tokens=2))


@pytest.mark.parametrize("split", ["liveprice", "pricecheck"])
def test_live_prices_cannot_be_answered_from_previous_round(split):
    jobs = d.jobs(split, ["compact"])
    refs = {x["id"]: x["branches"] for x in cost.b.read(d.HERE / (split + ".rules.jsonl"))}
    for j in jobs:
        case = j["case"]
        rule, unchanged = refs[case["id"]]
        assert d.normalized(rule) == d.normalized(unchanged)
        assert case["turns"][1]["sku"] != case["turns"][2]["sku"]
        assert len(d.storefront(case)["groups"]) == 2
        for i in (1, 2):
            sample = d.snapshot(case, i)
            cards = {x["sku"]: dict(price=x["price"], **x["specs"]) for x in sample["items"]}
            assert d.solve(cards, rule) == case["turns"][i]["sku"]
            assert len(d.storefront(case, i)["groups"]) == 3
            assert case["distractor"]["price"] < min(case["prices"][i - 1].values())


def test_compare_decision_requests_separately_from_initial_browsing():
    for key in ("confirm", "repeat"):
        paths = [cost.ARCHIVE / (key + ".turns.jsonl")]
        if key == "confirm":
            paths.append(cost.ARCHIVE / "confirm.route.jsonl")
        data = {r["id"]: r["turns"] for path in paths for r in cost.b.read(path)}
        for j in d.jobs("confirm", ["compact"]):
            for i in (1, 2):
                first = lambda arm: data[j["case"]["id"] + "-" + arm][i]["steps"][0]["input"]
                assert first("compact") == first("route")


def test_repair_reuses_identical_failed_first_choice():
    before, after = [
        {r["id"]: r for r in cost.b.read(cost.ARCHIVE / (k + ".turns.jsonl"))}
        for k in ("liveprice", "repair")
    ]
    old = before.pop("L02-compact")["turns"]
    new = after.pop("L02-compact")["turns"]
    assert before == after and old[0] == new[0]
    assert old[1]["steps"][0] == new[1]["steps"][0]
    assert old[1]["steps"][1]["input"] != new[1]["steps"][1]["input"]
    assert old[1]["result"]["errors"] and not new[1]["result"]["errors"]
