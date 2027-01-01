"""不发送模型请求。覆盖标签隔离、工具自由度、对照组同源、完整性与误计分。"""

import asyncio
import json
from itertools import permutations

import pytest
import httpx
from evaluation.autonomy import run as runner
from evaluation.autonomy import report as audit
from evaluation.autonomy import snapshot as probe
from evaluation.autonomy.market import Market


def read(name):
    return runner.b.read(runner.HERE / (name + ".jsonl"))


def records(name):
    return runner.b.read(runner.ARCHIVE / (name + ".jsonl"))


@pytest.mark.parametrize("split", ["holdout", "contrast", "wide", "novel"])
def test_no_answers_in_runtime_job(split):
    for job in runner.tasks(split):
        assert all(set(t) == {"q", "changes"} for t in job["script"])
        assert len(job["script"]) == 5
        assert "priorities" not in job and "answer" not in job
    for sample in records(split) if split == "novel" else records(split + ".release"):
        assert all(audit.free(t["steps"][0]) and not t["steps"][0]["pool"] for t in sample["turns"])


@pytest.mark.parametrize("split", ["contrast", "wide", "novel"])
def test_counterfactual_pairs_keep_common_prefix_and_flip_winner(split):
    cases = read(split)
    for a, b in zip(cases[::2], cases[1::2], strict=True):
        assert a["seed"] == b["seed"] and a["turns"][:4] == b["turns"][:4]
        assert a.get("products") == b.get("products")
        assert a["factor"] == b["factor"]
    arm = "agent" if split == "novel" else "release"
    source = records(split if split == "novel" else split + ".release")
    assert "ok" in audit.evaluate(split, source)[arm]["opposites"]


@pytest.mark.parametrize("split", ["wide", "novel"])
def test_no_position_leak_and_same_input_for_each_method(split):
    jobs = list(probe.jobs(split))
    for i in range(0, len(jobs), 3):
        group = jobs[i : i + 3]
        assert {j["mode"] for j in group} == {"direct", "plan", "staged"}
        assert len({probe.body(j)["messages"][-1]["content"] for j in group}) == 1
        assert all("tools" not in probe.body(j) and "answer" not in j["user"] for j in group)
        assert len(group[0]["user"]["products"]) == 6
    for c in read(split):
        items = {x["sku"]: dict(x) for x in c["products"]}
        for t in c["turns"][3:]:
            for k, change in t.get("changes", {}).items():
                items[k].update(change)
            expected = audit.solve(items, items, t)
            assert all(audit.solve(items, order, t) == expected for order in permutations(items))


def test_mock_filters_and_uses_fresh_values():
    m = Market("readonly", True)
    x = next(iter(m.items.values()))
    sku = x["sku"]
    m.start(1, {sku: {"price": 321, "stock": 0}})

    def fetch(params):
        req = httpx.Request("GET", "https://synthetic.invalid/api/user/product/candidates", params=params)
        return m.serve(req).json()["data"]["groups"]

    assert all(g["variants"][0]["skuId"] != sku for g in fetch({"category": x["category"]}))
    assert not fetch({"category": "no_match"})
    assert not fetch({"budgetFen": "1"})
    result = fetch({"ids": [sku]})
    assert len(result) == 1 and result[0]["variants"][0]["totalFen"] == 32100
    with pytest.raises(ValueError):
        m.serve(httpx.Request("POST", "https://synthetic.invalid/api/user/cart"))


def test_first_ranked_or_forced_card_does_not_count_as_free():
    t = next(t for r in records("holdout.release") for t in r["turns"] if "decide_shortlist" in t["tools"])
    step, sku, args = audit.choice_step(t)
    rule = dict(kind="pick", budget=args.get("budget_yuan"), **args["priorities"][0])
    items = {s: dict(price=i) for i, s in enumerate(step["pool"])}

    def score():
        return audit.proposals(t, items, rule, items, sku, set(args["eligible_skus"]))

    assert score()["free_correct"]
    step["ranked"] = True
    assert not score()["free_correct"] and score()["first_sku"]
    step["ranked"] = False
    step["policy"] = "required"
    assert not score()["free_correct"]


def test_same_sku_with_missing_equal_contender_fails_stage_check():
    products = dict(a=dict(price=4, specs=dict(speed=10)), b=dict(price=5, specs=dict(speed=10)))
    stages = [dict(field="speed", direction="max"), dict(field="price", direction="min")]
    expected = dict(priorities=stages)
    answer = dict(
        sku="a",
        stages=[dict(stages[0], best=10, remaining=["a", "b"]), dict(stages[1], best=4, remaining=["a"])],
    )
    assert probe.valid_stages(products, set(products), expected, answer)
    answer["stages"][0]["remaining"].pop()
    assert not probe.valid_stages(products, set(products), expected, answer)


def test_fresh_snapshots_and_duplicate_replay_detection(tmp_path):
    data = records("novel")
    path = tmp_path / "tamper.jsonl"

    def write(rows):
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))

    for rows, pattern in [(data[:-1], "不完整"), (data + data[:1], "重复")]:
        write(rows)
        with pytest.raises(ValueError, match=pattern):
            asyncio.run(runner.run("novel", path))
    for r in data:
        r["turns"][0]["steps"][0]["input"] = "edited"
    write(data)
    with pytest.raises(ValueError, match="请求变化"):
        asyncio.run(runner.run("novel", path))


def test_final_snapshots_are_reproducible():
    result = asyncio.run(probe.measure(runner.ARCHIVE / "novel.snapshot.jsonl", split="novel"))
    assert [result[k]["correct"] for k in ("direct", "plan", "staged")] == [13, 12, 22]
    assert result["staged"]["strict"] == 19 and result["staged"]["both"] == 6
