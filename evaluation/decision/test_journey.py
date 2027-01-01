"""全程合成模型响应。禁止实际联网，覆盖运行时动态工具、判分和离线重放。"""

import asyncio
from copy import deepcopy
import json
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from evaluation.decision import journey as j
from evaluation.decision.journey import A, B, CASES
from tests.runtime.test_feedback import call, say


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    async def denied(*args, **kwargs):
        raise AssertionError("unexpected network")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", denied)


def show(*skus, **kw):
    return [
        call("catalog", inspect_only=True, display_limit=len(skus)),
        call("show_products", skus=list(skus), **kw),
    ]


def compare(sku, op=None):
    light, price = dict(field="weight_g", direction="min"), dict(field="price", direction="min")
    plan = dict(priorities=[light if op else price])
    if op:
        plan.update(extra_yuan=dict(op=op, value=410), premium_ok=op == "lte")
    return show(
        A, B, plan=plan, focus=["price"], comparison=dict(sku=sku, **(price if sku == A else light))
    )


SCRIPTS = [
    [call("prepare_purchase", position=1)],
    [call("prepare_purchase", source="inspection", position=1)],
    show(A, focus=["price"]),
    show(B, focus=["stock", "price"]),
    compare(A),
    [say("目前缺少两款的用户评价，无法判断口碑。")],
    compare(B, "lte"),
    compare(A, "lt"),
]


def simulate(i, script, *, question=None):
    replies = iter(script)
    case = CASES[i] if question is None else CASES[i]._replace(question=question)

    def model(req):
        body = json.loads(req.content)
        assert str(req.url) == j.ORIGIN + "/chat/completions"
        assert body["temperature"] == 0 and body["thinking"] == {"type": "disabled"}
        available = {t["function"]["name"] for t in body["tools"]}
        if case.kind == "inspect":
            assert "prepare_purchase" not in available
        if body["messages"][-1]["role"] == "user":
            assert "show_products" not in available and "get_fulfillment" not in available
            assert "最近单独核对" in body["messages"][-1]["content"]
            if case.kind == "buy":
                assert "prepare_purchase" in available
        elif body["messages"][-1].get("role") == "tool" and len(script) == 2:
            assert "show_products" in available
        msg = next(replies).model_dump(exclude_none=True)
        return httpx.Response(
            200,
            json=dict(
                choices=[dict(message=dict(msg, reasoning_content="discard"))],
                usage=dict(total_tokens=77),
                debug="discard",
            ),
        )

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            return await j.turn(case, client=client)

    return asyncio.run(exercise())


def test_journeys_and_replay(monkeypatch, capsys):
    rows = [simulate(i, script) for i, script in enumerate(SCRIPTS)]
    assert [r["result"]["errors"] for r in rows] == [[] for _ in CASES]
    saved = "\n".join(map(json.dumps, rows))
    assert "discard" not in saved and all(
        s["usage"] == {"total_tokens": 77} for r in rows for s in r["steps"]
    )
    monkeypatch.setattr(Path, "read_text", lambda *_a, **_k: saved)
    j.main(["--replay", "memory"])
    assert json.loads(capsys.readouterr().out) == dict(passed=8, total=8, calls=13, failures={})
    for change in ("input", "steps", "result"):
        row = deepcopy(rows[3])
        if change == "input":
            row["steps"][1]["input"] = "drift"
        elif change == "steps":
            row["steps"].append(row["steps"][0])
        else:
            row["result"]["skus"] = [A]
        with pytest.raises(ValueError):
            asyncio.run(j.turn(CASES[3], replay=row))


@pytest.mark.parametrize(
    "i,script,error",
    [
        (0, SCRIPTS[1], "sku"),
        (1, SCRIPTS[0], "confirmation"),
        (3, show(B, focus=["price"]), "stock"),
        (4, compare(B, "lte"), "choice"),
        (5, [say("缺乏用户评论，不过第二款口碑更好。")], "unsupported"),
        (6, compare(A, "lt"), "choice"),
        (7, compare(B, "lte"), "choice"),
    ],
)
def test_counterexamples(i, script, error):
    assert error in simulate(i, script)["result"]["errors"]


def test_cancelled_purchase_cannot_preview():
    denied = simulate(2, SCRIPTS[0])["result"]
    assert denied["action"] is None and denied["stop"] != "preview"
    assert "prepare_purchase" not in denied["tools"] and denied["reads"] == 0
    assert "preview" not in denied["errors"] and "sku" in denied["errors"]
    positive = simulate(0, SCRIPTS[0], question="不买第二款，就买第一款。")["result"]
    assert not positive["errors"] and positive["action"] == "purchase"


def test_grader_rejects_preview_even_on_correct_inspection():
    with patch.object(j, "evaluate", wraps=j.evaluate) as spy:
        assert not simulate(2, SCRIPTS[2])["result"]["errors"]
    case, data, ctx, reads, inspecting = spy.call_args.args
    ctx.previews, ctx.preview_snapshot = [A], dict(sku=A)
    data.update(action="purchase", stop_reason="preview")
    assert j.evaluate(case, data, ctx, reads, inspecting)["errors"] == ["action", "preview"]


def test_limit_and_alternate_evidence_path():
    row = simulate(
        0, [call("get_product_schema", category=c) for c in ("笔记本", "laptop", "电脑", "平板")]
    )
    assert len(row["steps"]) == 4 and row["result"]["stop"] == "limit" and row["result"]["errors"]
    assert not simulate(5, show(A, B, unknown=["口碑"]))["result"]["errors"]


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--live"],
        ["--out", "x"],
        ["--replay", "x", "--out", "y"],
        ["--liv", "--out", "x"],
        ["--live", "--out", __file__],
    ],
)
def test_guardrails(argv, monkeypatch):
    for name, value in dict(
        OPENAI_BASE_URL=j.ORIGIN, OPENAI_MODEL_ID=j.MODEL, OPENAI_API_KEY="fake-key"
    ).items():
        monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit) as exc:
        j.main(argv)
    assert exc.value.code == 2 or "FileExistsError" in str(exc.value)
