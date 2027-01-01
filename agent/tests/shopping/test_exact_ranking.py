"""显式排序只比较本次查询中可验证的值。所有目录和游标均来自本地桩。"""
from unittest.mock import AsyncMock

import pytest

from app.shopping.schemas import Search, Selection
from app.shopping.shortlist import RankedPool
from app.tools.catalog import Shopping


WEIGHT = dict(field="weight_g", direction="min")
PRICE = dict(field="price", direction="min")
QUOTE = "按重量从轻到重给我前两款"
QUESTION = "8000元内的笔记本，" + QUOTE


def page(rows, cursor=None):
    return dict(groups=[
        dict(model=dict(name=spu, category="laptop", id=spu, brand=brand), variants=[
            dict(skuId=sku, available=stock, totalFen=price * 100, attributes=dict(weight_g=weight))])
        for sku, spu, weight, price, brand, stock in rows], next=cursor)


def store(*pages):
    shop = Shopping(None, False, None, [])
    shop.question = QUESTION
    shop.read = AsyncMock(side_effect=pages)
    return shop


def search(**kwargs):
    return Search(**{**dict(category="laptop", display_limit=2, budget_yuan=8000,
                            rank_quote=QUOTE, preferences=[WEIGHT]), **kwargs})


@pytest.mark.anyio
async def test_cheaper_variant_cannot_displace_the_lighter_variant_of_the_same_model():
    rows = [("Y", "Y", 1000, 4500, "B", 1), ("X-heavy", "X", 1850, 2999, "C", 1)]
    rows += [(f"Z{i}", f"Z{i}", 1300+i, 6000, "D", 1) for i in range(30)]
    rows += [("X-light", "X", 1150, 5299, "C", 1), ("expensive", "A", 777, 8001, "A", 1),
             ("sold", "S", 800, 5000, "A", 0)]
    shop = store(*(page(rows[i:i+8], str(i+8) if i+8 < len(rows) else None) for i in range(0, len(rows), 8)))
    result = await shop.catalog(search())
    assert result["display"]["ranked_skus"] == ["Y", "X-light"]
    assert result["scope"] == dict(matched=33, comparable=33, pages=5, requested=2, diversity="spu",
                                   by=[dict(**WEIGHT, label=shop.attributes.fields("laptop")["weight_g"]["label"])])
    assert "rank_quote" not in shop.context.requirements
    for wrong in (["X-light", "Y"], ["X-light"], [], ["Y", "Y"]):
        issue = await shop.select(Selection(skus=wrong))
        assert issue.code == "invalid_selection" and issue.facts["cause"] == "ranking"
        assert not shop.cards and not shop.context.recent
    await shop.select(Selection(skus=["Y", "X-light"]))
    assert shop.context.recent == ["Y", "X-light"]
    assert {f.sku for f in shop.bindings if f.field == "weight_g"} == {"Y", "X-light"}


@pytest.mark.parametrize("mode,expected", [
    ("brand", ["A", "D"]), ("spu", ["A", "B", "D"]), ("none", ["A", "B", "C"]),
])
@pytest.mark.parametrize("step", [1, 3, 7])
def test_group_before_limit_normalize_capacity_and_break_ties_by_price_then_sku(mode, expected, step):
    fields = {"disk": dict(label="存储", dataType="CAPACITY")}
    rows = [
        ("C", "X", "ＡＣＭＥ", "1TB", 5000), ("B", "Y", " acme ", "1000GB", 5000),
        ("D", "Z", "Beta", "512GB", 1000), ("A", "X", "Acme", "1TB", 4000),
        ("E", "T", "Other", "1TB + 1TB", 1), ("G", "U", "Other", None, 1)]
    pool = RankedPool(fields, [dict(field="disk", direction="max"), PRICE], limit=3, diversity=mode)
    for i in range(0, len(rows), step):
        batch = rows[i:i+step]
        pool.add({k:dict(brand=b, specs={"disk":size}, yuan=y) for k, _, b, size, y in batch},
                 {k:m for k, m, *_ in batch})
    assert list(pool.finish()[0]) == expected
    assert pool.matched == 6 and pool.comparable == 4


@pytest.mark.anyio
async def test_no_comparable_data_is_not_no_stock_and_soft_preferences_still_allow_missing_values():
    data = page([("x", "X", None, 3000, "A", 1)])
    shop = store(data, data)
    issue = await shop.catalog(search())
    assert issue.code == "no_selection" and issue.facts["scope"]["matched"] == 1
    assert not shop.ranking and not shop.adjustments and not shop.failed_constraints
    result = await shop.catalog(search(rank_quote=None))
    assert [p["sku"] for p in result["products"]] == ["x"]
    assert "ranked_skus" not in result["display"]


@pytest.mark.anyio
async def test_missing_brand_and_too_few_groups_do_not_get_filler_cards():
    shop = store(page([("a", "X", 300, 1, None, 1), ("b", "Y", 700, 1, "B", 1), ("c", "Z", 800, 1, "B", 1)]))
    shop.question = "不同品牌里最轻的两款"
    result = await shop.catalog(search(diversity="brand", rank_quote="最轻的两款"))
    assert result["display"]["ranked_skus"] == ["b"]
    assert result["scope"]["comparable"] == 2 and result["scope"]["matched"] == 3


@pytest.mark.anyio
@pytest.mark.parametrize("args", [dict(rank_quote="最贵"), dict(preferences=[]), dict(inspect_only=True),
                                 dict(preferences=[dict(field="cpu", direction="max")])])
async def test_invalid_ranking_does_not_change_state_or_query_the_store(args):
    shop = store()
    shop.context.budget = 6000
    issue = await shop.catalog(search(**args))
    assert issue.code == "invalid_filters" and shop.context.budget == 6000
    shop.read.assert_not_called()


@pytest.mark.anyio
async def test_repeated_cursor_discards_all_results_and_previous_receipt():
    rows = [("a", "X", 1000, 5000, "B", 1)]
    shop = store(page(rows), page(rows, "again"), page(rows, "again"))
    await shop.catalog(search())
    assert shop.ranking
    issue = await shop.catalog(search())
    assert issue.code == "store_unavailable"
    assert not shop.candidates and not shop.ranking


@pytest.mark.anyio
async def test_weight_notes_follow_sku_and_plain_price_quotes_use_no_template():
    data = page([("a", "X", 1100, 1500, "Y", 1), ("b", "Y", 1300, 1250, "Y", 1)])
    data["groups"][0]["variants"][0]["attributes"]["weight_note"] = "机型参考值，因配置而异"
    shop = store(data)
    await shop.catalog(search())
    reply = await shop.select(Selection(skus=["a", "b"]))
    assert reply.answer.count("机型参考值") == 1
    assert "机型参考值" in next(f.display for f in shop.bindings if f.field == "weight_g" and f.sku == "a")
    shop = store(data)
    shop.question = "最便宜的"
    result = await shop.catalog(Search(display_limit=1, rank_quote=shop.question, preferences=[PRICE]))
    assert result["display"]["ranked_skus"] == ["b"]


@pytest.mark.anyio
async def test_empty_bounded_catalog_with_only_ranking_has_no_relaxable_filters(monkeypatch):
    shop = store({"groups": [], "categories": [dict(id="laptop", label="笔记本")]})
    monkeypatch.setenv("SALEGENT_BOUNDED_CATALOG", "true")
    issue = await shop.catalog(search(budget_yuan=None))
    assert issue.code == "no_matches" and not shop.ranking
