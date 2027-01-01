"""商品可见性、选择一致性和购买确认边界。无需外部网络。"""

from itertools import permutations
from unittest.mock import AsyncMock

import httpx
import pytest

from app.runtime.loop import Feedback
from app.shopping import group_choice as choice
from app.shopping.schemas import Selection
from app.tools.catalog import Shopping


def directory(n=3):
    return dict(
        groups=[
            dict(
                model=dict(name=f"款式{i}", category="laptop", brand="模拟"),
                variants=[
                    dict(
                        skuId=f"m{i}",
                        attributes=dict(ram_gb=16 if i else 8),
                        totalFen=100 * (3999 + 100 * i),
                        available=3,
                    )
                ],
            )
            for i in range(n)
        ]
    )


def make_shop(http=None):
    shop = Shopping(http, False, None, ["m0", "m1", "m2"])
    shop.context.recent = list(shop.recent)
    shop.context.cards = [
        dict(sku=s, category="laptop", name=s, configuration={}, shown_fen=100) for s in shop.recent
    ]
    shop.context.category = "laptop"
    shop.question = "原来那三台优先大内存，内存相同选便宜款。"
    return shop


def decision(**kw):
    return choice.DetailedDecision(
        **dict(
            dict(
                priorities=[dict(field="ram_gb", direction="max"), dict(field="price", direction="min")],
                eligible_skus=["m0", "m1", "m2"],
                sku="m1",
            ),
            **kw,
        )
    )


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("SALEGENT_BOUNDED_CATALOG", "false")
    monkeypatch.setenv("SALEGENT_CATALOG_RANKING", "false")


@pytest.mark.anyio
@pytest.mark.parametrize("order", list(permutations(range(3))))
async def test_read_does_not_choose_or_reorder(order):
    shop = make_shop()
    shop.read = AsyncMock(return_value=dict(groups=[directory()["groups"][k] for k in order]))
    tools = dict(shop.tools)
    choice.install(shop, tools)
    assert not tools["decide_shortlist"].available()
    await choice.review(shop, choice.Review(scope="original"))
    assert tools["decide_shortlist"].available() and not shop.cards
    assert (await shop.select(Selection(skus=["m2"]))).code == "needs_permission"
    assert (await choice.decide(shop, decision(sku="m2"))).code == "invalid_selection"
    assert not shop.cards and not shop.action
    assert (
        await choice.decide(shop, decision(sku="m2", priorities=[dict(field="price", direction="max")]))
    ).code == "invalid_selection"
    result = await choice.decide(shop, decision())
    assert result.reason == "answered" and [x["sku"] for x in shop.cards] == ["m1"]
    assert shop.context.recent == ["m0", "m1", "m2"] and shop.context.inspected[0]["sku"] == "m1"
    assert shop.read.await_count == 1 and not shop.action


@pytest.mark.anyio
async def test_inherited_budget_and_inventory_cannot_be_ignored():
    shop = make_shop()
    shop.context.budget = 4150
    data = directory()
    data["groups"][1]["variants"][0]["available"] = 0
    shop.read = AsyncMock(return_value=data)
    await choice.review(shop, choice.Review(scope="original"))
    assert (await choice.decide(shop, decision(budget_yuan=9999))).code == "invalid_selection"
    assert (await choice.decide(shop, decision())).code == "invalid_selection"
    assert (await choice.decide(shop, decision(eligible_skus=["m0"], sku="m0"))).reason == "answered"
    assert shop.context.budget == 4150 and not shop.action


@pytest.mark.anyio
async def test_reuse_constraints_after_choice():
    shop = make_shop()
    shop.read = AsyncMock(return_value=directory())
    await choice.review(shop, choice.Review(scope="original"))
    plan = decision(
        budget_yuan=4099, limits=[dict(field="ram_gb", op="gte", value=16)], eligible_skus=["m1"]
    )
    assert (await choice.decide(shop, plan)).reason == "answered"
    assert shop.context.budget == 4099
    assert shop.context.requirements["filters"] == [dict(field="ram_gb", operator="gte", value=16)]
    second = make_shop()
    second.context = shop.context
    second.read = AsyncMock(return_value=directory())
    await choice.review(second, choice.Review(scope="original"))
    assert isinstance(await choice.decide(second, decision()), Feedback)
    assert not second.action and not second.cards


@pytest.mark.anyio
@pytest.mark.parametrize("count", [6, 13, 30])
async def test_category_scope_requires_all_candidates_and_all_ties(count):
    def serve(req):
        assert req.method == "GET" and req.url.path.endswith("/storefront")
        return httpx.Response(200, json=dict(code=1, data=directory(count)))

    async with httpx.AsyncClient(
        base_url="https://synthetic.invalid", transport=httpx.MockTransport(serve)
    ) as http:
        shop = make_shop(http)
        data = await choice.review(shop, choice.Review(scope="category"))
        if count > 12:
            assert isinstance(data, Feedback) and not choice.ready(shop)
            return
        assert len(data["products"]) == 6 and not shop.ranking
        ids = list(shop.candidates)
        steps = [
            dict(field="ram_gb", direction="max", best=16, remaining=["m1"]),
            dict(field="price", direction="min", best=4099, remaining=["m1"]),
        ]
        bad = await choice.decide(shop, decision(eligible_skus=ids, stages=steps))
        assert isinstance(bad, Feedback) and not shop.action and not shop.cards
        steps[0]["remaining"] = ids[1:]
        good = await choice.decide(shop, decision(eligible_skus=ids, stages=steps))
        assert good.reason == "answered" and shop.cards[0]["sku"] == "m1" and not shop.action


@pytest.mark.anyio
async def test_unlisted_item_and_missing_data_do_not_create_a_winner():
    shop = make_shop()
    shop.read = AsyncMock(return_value=directory(2))
    assert isinstance(await choice.review(shop, choice.Review(scope="original")), Feedback)
    assert not choice.ready(shop)
    broken = directory()
    broken["groups"][1]["variants"][0]["attributes"].clear()
    shop.read = AsyncMock(return_value=broken)
    await choice.review(shop, choice.Review(scope="original"))
    assert isinstance(await choice.decide(shop, decision()), Feedback)
    assert not shop.cards and not shop.action
