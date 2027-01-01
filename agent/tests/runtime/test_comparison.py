"""两张卡的建议必须与最终绑定的事实一致。这里故意注入错误，不测试真实模型错误率。"""
from unittest.mock import AsyncMock

import pytest

from app.response.cards import product_facts
from app.runtime.orchestration import run_agent_turn
from app.session.context import ChatContext
from app.shopping.attributes import file_schemas
from app.shopping.schemas import Selection
from app.tools.catalog import Shopping
from app.tools.orders import OrderTools
from tests.runtime.test_feedback import call, store


def products():
    return [
        dict(sku="aa", name="甲款", category="laptop", yuan=6000, stock=2,
             specs=dict(ram_gb=16, weight_g=1200, ssd_label="512GB")),
        dict(sku="bb", name="乙款", category="laptop", yuan=7000, stock=2,
             specs=dict(ram_gb=32, weight_g=1800, ssd_label="1TB")),
    ]


def show(cards, sku, field, direction, **opts):
    args = Selection(skus=[c["sku"] for c in cards], focus=["price"],
                     comparison=dict(sku=sku, field=field, direction=direction), **opts)
    return product_facts(cards, args, ChatContext(), False, metadata=file_schemas())


@pytest.mark.parametrize("reverse", [False, True])
def test_sku_not_position_and_expensive_choice(reverse):
    cards = products()[::-1] if reverse else products()
    wanted = "第一款" if reverse else "第二款"
    answer = show(cards, "bb", "ram_gb", "max", explanation="第二款更便宜。")
    assert f"建议选{wanted}" in answer and f"{wanted}贵 1000元" in answer
    assert "16GB" in answer and "更便宜" not in answer
    assert "建议选" not in show(cards, "bb", "price", "min")
    assert "建议选" not in show(cards, "xx", "price", "min")


def test_equal_and_missing_fields():
    cards = products()
    cards[1]["yuan"] = cards[0]["yuan"]
    result = show(cards, "aa", "price", "min")
    assert "两款价格相同" in result and "建议选" not in result
    del cards[0]["specs"]["weight_g"]
    result = show(cards, "bb", "weight_g", "min")
    assert "缺少" in result and "建议选" not in result
    result = show(cards, "bb", "ram_gb", "max", unknown=["实测性能"])
    assert "无法核实实测性能" in result and "建议选" not in result


def test_capacity_normalized_and_bad_units_rejected():
    cards = products()
    assert "488GB" in show(cards, "bb", "ssd_label", "max")
    cards[0]["specs"]["ssd_label"] = "1 TB"
    assert "两款存储空间相同" in show(cards, "bb", "ssd_label", "max")
    cards[0]["specs"]["ssd_label"] = "100MB"
    assert "建议选" not in show(cards, "bb", "ssd_label", "max")
    cards[0]["yuan"] = 6999.99
    assert "0.01元" in show(cards, "aa", "price", "min")


@pytest.mark.anyio
@pytest.mark.parametrize("note,expected", [
    ("第二款更便宜，建议选第二款。", False),
    ("第一款更便宜，建议选第一款。", True),
    ("如果优先考虑价格，建议选第一款。", True),
    ("如果更想省钱，建议选第一款。", True),
    ("第二款特别划算，闭眼买。", False),
])
async def test_legacy_price_in_real_loop(note, expected):
    data = store()
    data["groups"] = data["groups"][:2]
    for row, price in zip(data["groups"], (600000, 700000)):
        row["variants"][0]["totalFen"] = price
    shop = Shopping(None, False, None, [])
    shop.read = AsyncMock(return_value=data)
    model = AsyncMock(side_effect=[
        call("catalog", budget_yuan=8000, display_limit=2),
        call("show_products", skus=["mac", "pc"], focus=["price"], explanation=note),
    ])
    ctx = ChatContext()
    result = await run_agent_turn("哪款更便宜？", OrderTools(None), model, context=ctx, shopping=shop)
    answer = result["answer"]
    assert "第二款贵 1000元" in answer and "第二款更便宜" not in answer
    assert ("建议选第一款" in answer) is expected
    assert "建议选第二款" not in answer and "闭眼买" not in answer and result["action"] is None
    ctx.remember("哪款更便宜？", result)
    history = ctx.history[-1]["content"]
    assert "1000元" not in history and "6,000" not in history and "省钱" not in history


@pytest.mark.anyio
async def test_wrong_sku_requires_repair_before_display():
    shop = Shopping(None, False, None, [])
    shop.read = AsyncMock(return_value=store())
    model = AsyncMock(side_effect=[
        call("catalog", display_limit=2),
        call("show_products", skus=["mac", "pc"], comparison=dict(sku="old", field="price", direction="min")),
        call("show_products", skus=["mac", "pc"], focus=["price"]),
    ])
    result = await run_agent_turn("比较两款", OrderTools(None), model, shopping=shop)
    assert "两款价格相同" in result["answer"]
    assert result["model_calls"] == 3 and not result["action"]
    shop.read.assert_awaited_once()


@pytest.mark.anyio
@pytest.mark.parametrize("winner,delta", [("bb", "高 ¥500.00"), ("aa", "低 ¥500.00")])
async def test_replacement_delta_and_history_use_verified_sku(winner, delta):
    import json
    from app.shopping.schemas import Search

    shop = Shopping(None, False, None, [])
    shop.context.cards = [dict(sku="before", name="旧机", shown_fen=650000)]
    shop.candidates = {p["sku"]: p for p in products()}
    shop.models = {"aa": "甲", "bb": "乙"}
    shop.search = Search(display_limit=2, alternatives=True)
    field, direction = ("ram_gb", "max") if winner == "bb" else ("price", "min")
    result = await shop.select(Selection(skus=["aa", "bb"], comparison=dict(
        sku=winner, field=field, direction=direction)))
    assert f"旧机 相比{delta}" in result.answer
    assert shop.context.recent == ["aa", "bb"]
    refs = json.loads(shop.references())["推荐顺序 recommendation"]
    assert [r["position"] for r in refs if r.get("recommended_at_display")] == [1 if winner == "aa" else 2]
    shop.context.remember("换两款", dict(answer=result.answer, tools=["show_products"],
                           products=shop.cards, action=None, fact_refs=[vars(f) for f in shop.bindings]))
    assert "500.00" not in shop.context.history[-1]["content"]


def test_incompatible_measurement_notes_are_not_comparable():
    cards = products()
    cards[0]["specs"]["weight_note"] = "不含电源"
    cards[1]["specs"]["weight_note"] = "含电源"
    answer = show(cards, "aa", "weight_g", "min")
    assert "含电源" in answer and "建议选" not in answer and "重 600g" not in answer


@pytest.mark.parametrize("budget,op,limit,expected", [
    (7000, "lte", 1800, True), (7000, "lt", 1800, False), (6999, "lte", 1800, False),
])
def test_recheck_must_not_recommend_outside_saved_limits(budget, op, limit, expected):
    ctx = ChatContext(budget=budget, requirements={"filters": [
        dict(field="weight_g", operator=op, value=limit)]})
    choice = Selection(skus=["aa", "bb"], comparison=dict(sku="bb", field="ram_gb", direction="max"))
    result = product_facts(products(), choice, ctx, True, metadata=file_schemas())
    assert ("建议选第二款" in result) is expected
    assert "建议选第一款" not in result
