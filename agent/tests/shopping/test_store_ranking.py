"""商城返回的入选项仍需本地核对。故障时禁止把半份排名当成完整结果。"""
from copy import deepcopy
import json

import httpx
import pytest

from app.shopping.attributes import file_schemas
from app.shopping.schemas import Search, Selection
from app.shopping.store_ranking import can_rank
from app.tools.catalog import Shopping

pytestmark = pytest.mark.anyio


def request():
    return Search(category="laptop", rank_quote="最轻的两款", preferences=[dict(field="weight_g", direction="min")],
                  budget_yuan=8000, display_limit=2)


def ranked():
    return dict(categories=[dict(id="laptop",label="笔记本")], matched=201, comparable=199, rankedSkus=["A", "B"], groups=[
        dict(model=dict(id=sku, name="机型"+sku, brand=sku, category="laptop", contentVersion=5), variants=[
            dict(skuId=sku, totalFen=499900, available=2, attributes=dict(weight_g=str(grams)))])
        for sku, grams in [("B", 1300), ("A", 1200)]
    ])


@pytest.fixture(autouse=True)
def bounded(monkeypatch):
    monkeypatch.setenv("SALEGENT_BOUNDED_CATALOG", "true")
    monkeypatch.setenv("SALEGENT_CATALOG_RANKING", "true")


def shop_for(client):
    shop = Shopping(client, False, None, [])
    shop.attributes.schemas = deepcopy(file_schemas())
    shop.question = "预算八千，笔记本最轻的两款"
    return shop


async def test_compact_response_is_verified_and_full_counts_reach_cards():
    def respond(req):
        assert req.url.path == "/api/user/product/ranking"
        assert json.loads(req.content) == dict(category="laptop", budgetFen=800000, brand=None, filters=[],
            preferences=[dict(field="weight_g", direction="min")], diversity="spu", limit=2)
        return httpx.Response(200, json=dict(code=1, data=ranked()))
    async with httpx.AsyncClient(base_url="http://store", transport=httpx.MockTransport(respond)) as client:
        shop = shop_for(client)
        result = await shop.catalog(request())
        assert result["scope"]["matched"] == 201 and result["scope"]["comparable"] == 199
        assert result["scope"]["strategy"] == "store"
        assert all("content_version" not in row for row in result["products"])
        await shop.select(Selection(skus=["A","B"]))
        assert shop.context.cards[0]["content_version"] == 5
        assert shop.context.recent == ["A","B"]


@pytest.mark.parametrize("fault", ["upstream", "inverted", "sold_out", "over_budget", "wrong_category",
                                   "duplicate", "missing", "bad_counts", "wrong_sku", "wrong_field", "no_version", "zero_version"])
async def test_corrupt_or_failed_response_is_never_displayed_or_retried(fault):
    seen = []
    def respond(req):
        seen.append(req.url.path)
        row = ranked()
        v = row["groups"][0]["variants"][0]
        if fault == "upstream": return httpx.Response(503)
        if fault == "inverted": row["rankedSkus"].reverse()
        if fault == "sold_out": v["available"] = 0
        if fault == "over_budget": v["totalFen"] = 800001
        if fault == "wrong_category": row["groups"][0]["model"]["category"] = "desktop"
        if fault == "duplicate": v["skuId"] = "A"
        if fault == "missing": row["groups"].pop()
        if fault == "bad_counts": row["comparable"] = 202
        if fault == "wrong_sku": row["rankedSkus"][0] = "other"
        if fault == "no_version": row["groups"][0]["model"].pop("contentVersion")
        if fault == "zero_version": row["groups"][0]["model"]["contentVersion"] = 0
        if fault == "wrong_field": v["attributes"]["weight_g"] = "unknown"
        return httpx.Response(200, json=dict(code=1, data=row))
    async with httpx.AsyncClient(base_url="http://store", transport=httpx.MockTransport(respond)) as client:
        shop = shop_for(client)
        result = await shop.catalog(request())
        assert result.code == "store_unavailable" and not result.facts["retry"]
        assert shop.partial_catalog and not shop.candidates and not shop.ranking and not shop.cards
        assert seen == ["/api/user/product/ranking"]


async def test_old_store_falls_back_to_complete_query():
    seen = []
    def respond(req):
        seen.append(req.url.path)
        if req.url.path.endswith("ranking"): return httpx.Response(404)
        return httpx.Response(200, json=dict(code=1, data=dict(groups=ranked()["groups"])))
    async with httpx.AsyncClient(base_url="http://store", transport=httpx.MockTransport(respond)) as client:
        shop = shop_for(client)
        result = await shop.catalog(request())
        assert result["display"]["ranked_skus"] == ["A","B"]
        assert seen == ["/api/user/product/ranking", "/api/user/product/candidates"]


async def test_do_not_drop_post_filters_or_promote_soft_preferences(monkeypatch):
    async with httpx.AsyncClient(base_url="http://store") as client:
        shop = shop_for(client)
        shop.context.category = "laptop"
        req = request()
        assert can_rank(shop, req)
        for update in (dict(alternatives=True), dict(rank_quote=None), dict(inspect_only=True)):
            assert not can_rank(shop, req.model_copy(update=update))
        for needs in (dict(software={"product":"CAD"}),dict(also_required=["app"]),
                      dict(filters=[dict(field="os", operator="starts_with", value="Windows")])):
            shop.context.requirements = needs
            assert not can_rank(shop, req)
        shop.context.requirements = {}
        shop.context.excluded_skus = ["A"]
        assert not can_rank(shop, req)
        shop.context.excluded_skus.clear()
        monkeypatch.setenv("SALEGENT_CATALOG_RANKING","false")
        assert not can_rank(shop, req)


@pytest.mark.parametrize(("count", "reason"), [(0, "no_matches"), (6, "no_selection")])
async def test_known_empty_category_distinguishes_no_stock_and_incomparable_data(count, reason):
    def respond(req):
        data = dict(categories=[dict(id="laptop",label="笔记本")], matched=count,
                    comparable=0, rankedSkus=[], groups=[])
        return httpx.Response(200, json=dict(code=1, data=data))
    async with httpx.AsyncClient(base_url="http://store", transport=httpx.MockTransport(respond)) as client:
        shop = shop_for(client)
        result = await shop.catalog(request().model_copy(update={"budget_yuan":None}))
        assert result.code == reason and not shop.candidates and not shop.ranking


async def test_uncommon_unicode_brand_uses_single_grouping_implementation():
    async with httpx.AsyncClient(base_url="http://store") as client:
        shop = shop_for(client)
        shop.context.category = "laptop"
        shop.attributes.schemas["laptop"]["brands"] = ["Straße", "Strasse"]
        assert not can_rank(shop, request().model_copy(update={"diversity":"brand"}))
        assert can_rank(shop, request())
