"""验证双卡策略不改变用户指定的推荐对象，不依赖外部模型。"""

from unittest.mock import AsyncMock

import pytest

from app.shopping.attributes import file_schemas
from app.shopping.pair import verify_pair
from app.shopping.schemas import Selection
from app.tools.catalog import Shopping
from app.tools.orders import OrderTools
from app.runtime.orchestration import run_agent_turn
from app.session.context import ChatContext
from tests.runtime.test_comparison import products
from tests.runtime.test_feedback import call, store


def assess(plan, chosen="bb", *, cards=None, basis=("ram_gb", "max"), **opts):
    data = products() if cards is None else cards
    args = dict(skus=[x["sku"] for x in data], plan=plan, **opts)
    if chosen:
        args["comparison"] = dict(sku=chosen, field=basis[0], direction=basis[1])
    return verify_pair(data, Selection(**args), file_schemas())


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize(
    "op,value,sku",
    [
        ("lt", 999.99, "aa"),
        ("lt", 1000, "aa"),
        ("lt", 1000.01, "bb"),
        ("lte", 999.99, "aa"),
        ("lte", 1000, "bb"),
        ("lte", 1000.01, "bb"),
    ],
)
def test_premium_boundaries_do_not_replace_model_sku(op, value, sku, reverse):
    cards = products()[:: -1 if reverse else 1]
    plan = dict(priorities=[dict(field="ram_gb", direction="max")], extra_yuan=dict(op=op, value=value))
    verdict = assess(plan, sku, cards=cards, basis=("price", "min") if sku == "aa" else ("ram_gb", "max"))
    assert verdict.status == "verified" and verdict.sku == sku and "差价 1000元" in verdict.note
    rival = "bb" if sku == "aa" else "aa"
    blocked = assess(plan, rival, cards=cards)
    assert not blocked.sku and blocked.status == "conflict" and "建议选" not in blocked.note


def test_hard_constraints_intersect_price_and_storage():
    plan = dict(
        limits=[
            dict(field="price", op="lte", value=6000, matched=["aa"]),
            dict(field="ssd_label", op="gte", value=1000, matched=["bb"]),
        ],
        eligible_skus=[],
    )
    answer = assess(plan, None, no_match=True)
    assert answer.status == "none" and not answer.sku and "1000GB" in answer.note
    assert assess(plan).status == "conflict"
    for change in [["aa"], ["bb"], ["aa", "bb"]]:
        assert assess(dict(plan, eligible_skus=change)).status == "conflict"
    plan["limits"][0].update(value=7000, matched=["aa", "bb"])
    plan.update(eligible_skus=["bb"])
    assert assess(plan, basis=("ssd_label", "max")).sku == "bb"
    plan["limits"][0]["matched"] = ["bb"]
    assert assess(plan).status == "conflict"


def test_tie_and_unsupported_field_must_not_invent_evidence():
    cards = products()
    cards[1]["specs"]["ram_gb"] = 16
    plan = dict(priorities=[dict(field="ram_gb", direction="max")])
    assert assess(plan, cards=cards).status == "tie"
    plan["priorities"].append(dict(field="price", direction="min"))
    assert assess(plan, "aa", cards=cards, basis=("price", "min")).sku == "aa"
    assert assess(plan, "aa", cards=cards, unknown=["续航"]).status == "unknown"
    del cards[0]["specs"]["ram_gb"]
    assert assess(plan, cards=cards).status == "missing"
    assert assess(dict(plan, extra_yuan=dict(op="gt", value=100))).status == "invalid"


@pytest.mark.anyio
async def test_agent_exposes_facts_but_cannot_write_or_reuse_price_gap():
    data = store()
    data["groups"] = data["groups"][:2]
    for row, price, ram in zip(data["groups"], (563200, 631500), (16, 32)):
        v = row["variants"][0]
        v["totalFen"] = price
        v["attributes"]["ram_gb"] = ram
    shop = Shopping(None, False, None, [])
    shop.read = AsyncMock(return_value=data)
    model = AsyncMock(
        side_effect=[
            call("catalog", display_limit=2),
            call(
                "show_products",
                skus=["mac", "pc"],
                focus=["price"],
                plan=dict(
                    priorities=[dict(field="ram_gb", direction="max")],
                    eligible_skus=["mac", "pc"],
                    extra_yuan=dict(op="lt", value=683),
                    premium_ok=False,
                ),
                comparison=dict(sku="mac", field="price", direction="min"),
            ),
        ]
    )
    ctx = ChatContext()
    q = "显示两款。内存更大的差价必须低于 683 元才选，否则买低价款。只比较，不加购。"
    answer = await run_agent_turn(q, OrderTools(None), model, context=ctx, shopping=shop)
    observation = model.call_args_list[1].args[0][-1]["content"]
    assert "price_gap_yuan" in observation and "683" in observation and "matched" in observation
    assert "差价 683元" in answer["answer"] and "建议选第一款" in answer["answer"]
    assert answer["action"] is None and shop.read.await_count == 1
    ctx.remember(q, answer)
    assert "683" not in ctx.history[-1]["content"]


@pytest.mark.anyio
async def test_repair_locks_user_limits_and_reuses_snapshot():
    from app.shopping.schemas import Search

    shop = Shopping(None, False, None, [])
    shop.search = Search(display_limit=2)
    shop.candidates = {c["sku"]: c for c in products()}
    shop.models = {"aa": "A", "bb": "B"}
    plan = dict(priorities=[dict(field="ram_gb", direction="max")], extra_yuan=dict(op="lte", value=999))

    def choice(sku, rule):
        return Selection(
            skus=["aa", "bb"], plan=rule, comparison=dict(sku=sku, field="price", direction="min")
        )

    rejected = await shop.select(choice("bb", dict(plan, premium_ok=True)))
    assert rejected.facts["cause"] == "plan_conflict" and not shop.cards and not shop.context.recent
    for invalid in (None, dict(plan, extra_yuan=dict(op="lte", value=1000))):
        blocked = await shop.select(choice("bb", invalid))
        assert blocked.facts["cause"] == "plan_changed" and not shop.action
    allowed = await shop.select(choice("aa", dict(plan, premium_ok=False)))
    assert "建议选第一款" in allowed.answer and shop.context.recent == ["aa", "bb"] and not shop.action


@pytest.mark.parametrize(
    "question,allowed",
    [
        ("本想买这台，先不买了，只给我看现价。", False),
        ("想下单，不过先别帮我加入购物车。", False),
        ("我想确认加购，算了，不要加购。只查库存。", False),
        ("本来想买第一款，暂时不买。第二款还有货吗？", False),
        ("先不买第一款，我要买第二款。", True),
        ("不买第二台，就买第一台。", True),
        ("先别下单，给我看看第一台的加购预览。", True),
        ("原来先不买，现在决定购买第一台。", True),
        ("先别买，告诉我怎么买更划算？", False),
    ],
)
def test_last_explicit_purchase_instruction(question, allowed):
    shop = Shopping(None, False, None, ["mac", "pc"])
    shop.question = question
    assert bool(shop.has_purchase_target()) is allowed


def test_require_deciding_field_but_ignore_unused_tiebreaker():
    data = products()
    del data[1]["specs"]["weight_g"]
    preference = dict(field="weight_g", direction="min")
    plan = dict(priorities=[dict(field="ram_gb", direction="max"), preference])
    assert assess(plan, cards=data).sku == "bb"
    assert assess(plan, cards=data, basis=("price", "min")).status == "conflict"
    assert assess(plan, cards=data, basis=("price", "max")).status == "conflict"
    assert assess(plan, cards=data, basis=("ram_gb", "min")).status == "conflict"
    plan.update(limits=[dict(field="ram_gb", op="gte", value=32)], priorities=[preference])
    assert assess(plan, cards=data).sku == "bb"
    plan["limits"][0]["value"] = 16
    assert assess(plan, cards=data).status == "missing"
