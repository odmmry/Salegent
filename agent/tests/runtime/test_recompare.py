"""原卡复核不能冒充新检索、改顺序或处理交易。"""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError
from app.runtime.orchestration import run_agent_turn
from app.shopping.attributes import file_schemas
from app.shopping.recompare import refresh_pair, same_pair
from app.shopping.schemas import Selection, Search
from app.tools.registry import shopping_tools
from app.tools.catalog import Shopping
from app.tools.orders import OrderTools
from tests.runtime.test_feedback import store


def shop_for(text):
    shop = Shopping(None, False, None, ["pc", "mac"])
    shop.context.cards = [
        dict(sku=s, category="laptop", name=s, shown_fen=1, configuration={}) for s in shop.recent
    ]
    shop.context.recent = shop.recent.copy()
    shop.context.category = "laptop"
    shop.question = text
    shop.read = AsyncMock(return_value=store())
    return shop


@pytest.mark.parametrize(
    "question",
    [
        "不要之前的显示器，给我推荐两款耳机。",
        "刚才我只是给同事选显示器，现在我想给自己挑两款耳机。",
        "按之前的预算，推荐两款充电宝。",
        "刚才两款按原顺序列出，然后把第一台加购。",
        "按原顺序列两台，哪台游戏实测更好？",
        "刚才两款顺序对调，选便宜的。",
        "两款重新排序，优先价格低的。",
        "上面两款不要了，改看显示器，选轻的。",
    ],
)
def test_do_not_hijack_other_requests(question):
    assert not same_pair(shop_for(question))


def test_full_protocol_keeps_read_optimization(monkeypatch):
    monkeypatch.setenv("SALEGENT_COMPACT_DISPLAY", "false")
    shop = shop_for("刚才两款，按原顺序，选轻的。")
    assert same_pair(shop) and not shop.compact_display
    fn = shopping_tools(shop)["show_products"].schema("show_products")["function"]
    assert "Cutoff" in fn["parameters"]["$defs"]


def test_compressed_schema_does_not_weaken_server_validation(monkeypatch):
    monkeypatch.delenv("SALEGENT_COMPACT_DISPLAY", raising=False)
    shop = shop_for("原来的两款，推荐更轻的。")
    shop.candidates = {"mac": {}, "pc": {}}
    shop.search = Search(display_limit=2)
    tool = shopping_tools(shop)["show_products"]
    params = lambda: tool.schema("show_products")["function"]["parameters"]
    assert "Cutoff" not in params()["$defs"]
    assert "comparison" in params()["properties"]
    for text in ("差价刚好到要求也行", "最多多花两百块", "不超过1.3公斤，内存超过16GB"):
        shop.question = text
        assert "Cutoff" in params()["$defs"]
    shop.context.history = [dict(role="user", content="加价最多四百元")]
    shop.question = "还是之前的两款，改为严格小于。"
    assert "Cutoff" in params()["$defs"]
    shop.context.history.clear()
    shop.candidates.pop("pc")
    assert "plan" not in params()["properties"]
    with pytest.raises(ValidationError):
        tool.args(skus=["pc"], focus=["非法字段"])
    with pytest.raises(ValidationError):
        tool.args(skus=["pc"], inject=True)


@pytest.mark.anyio
async def test_refresh_loads_dynamic_fields_before_selection(monkeypatch):
    monkeypatch.setenv("SALEGENT_BOUNDED_CATALOG", "true")
    shop = shop_for("刚才两款，按原来排列，选价格低的。")
    data = store()
    data["groups"] = data["groups"][:2]
    for x in data["groups"]:
        x["model"]["category"] = "laptop"
    shop.read = AsyncMock(side_effect=[list(file_schemas().values()), data])
    packet = json.loads(await refresh_pair(shop))
    assert shop.read.call_args_list[0].args[0] == "product/schema"
    assert shop.read.call_args_list[1].args[0] == "product/candidates?ids=pc&ids=mac"
    assert packet["order"] == ["pc", "mac"] == [c["sku"] for c in packet["products"]]
    assert packet["fields"] and all(c["yuan"] > 1 for c in packet["products"])
    blocked = await shop.select(Selection(skus=["mac", "pc"]))
    assert blocked.facts["cause"] == "order" and not shop.cards and not shop.action


@pytest.mark.anyio
async def test_category_change_or_removed_item_does_not_lock():
    shop = shop_for("刚才两款按顺序列好，接着再推荐两台台式电脑")
    assert await refresh_pair(shop) is None
    shop.read.assert_not_called()
    shop.question = "原来的两台按原序展示，选价格低的。"
    data = store()
    data["groups"] = data["groups"][:1]
    shop.read = AsyncMock(return_value=data)
    assert await refresh_pair(shop) is None
    assert shop.pair_order is None and not shop.candidates and not shop.cards


@pytest.mark.anyio
async def test_recompare_timeout_has_no_action():
    shop = shop_for("刚才两款按原顺序，选内存大的。")

    async def slow(*args):
        await asyncio.sleep(1)

    shop.read = slow
    model = AsyncMock()
    result = await run_agent_turn(
        shop.question, OrderTools(None), model, context=shop.context, shopping=shop, seconds=0.01
    )
    assert result["stop_reason"] == "timeout" and result["action"] is None
    model.assert_not_awaited()


@pytest.mark.anyio
async def test_no_fast_recommendation_for_unavailable_item():
    shop = shop_for("刚才两款按原顺序，选轻的。")
    data = store()
    data["groups"][1]["variants"][0]["available"] = 0
    shop.read = AsyncMock(return_value=data)
    assert await refresh_pair(shop) is None
    assert shop.pair_order is None and not shop.candidates and not shop.action


@pytest.mark.parametrize("op", ["lt", "lte", "gt", "gte", "eq"])
def test_price_feedback_reports_numeric_relation_without_selecting_a_winner(op):
    from app.shopping.pair import price_checks
    from app.shopping.schemas import PairPlan

    cards = [dict(sku="a", yuan=459.01), dict(sku="b", yuan=459)]
    rule = dict(field="price", op=op, value=459, matched=["outside"])
    plan = PairPlan(limits=[rule])
    assert price_checks(cards, plan)["price_checks"] == [
        dict(sku="a", condition=op, yuan="459.01 > 459.0"),
        dict(sku="b", condition=op, yuan="459 = 459.0"),
    ]
    assert not price_checks(cards, PairPlan(limits=[dict(rule, matched=None)]))
    assert not price_checks(cards, PairPlan(limits=[dict(rule, field="ram_gb")]))
