"""模型提交数值条件，程序只能在当前范围内读数据；不能补造并列排序或产生购买预览。"""

from unittest.mock import AsyncMock
import httpx
import pytest
from pydantic import ValidationError

from app.shopping import group_choice as choice, plans
from app.runtime.loop import Feedback
from .test_group_choice import make_shop, directory, decision


@pytest.fixture(autouse=True)
def local(monkeypatch):
    monkeypatch.setenv("SALEGENT_BOUNDED_CATALOG", "false")
    monkeypatch.setenv("SALEGENT_CATALOG_RANKING", "false")


def policy(**kw):
    return choice.Rules(
        **dict(
            dict(priorities=[dict(field="ram_gb", direction="max"), dict(field="price", direction="min")]),
            **kw,
        )
    )


def server(data):
    def serve(req):
        assert req.method == "GET" and req.url.path.endswith("/storefront")
        return httpx.Response(200, json=dict(code=1, data=data))

    return httpx.AsyncClient(base_url="https://synthetic.invalid", transport=httpx.MockTransport(serve))


@pytest.mark.anyio
async def test_do_not_guess_sku_or_buy_on_an_ambiguous_request():
    shop = make_shop()
    tools = dict(shop.tools)
    choice.install(shop, tools)
    assert tools["ask_which"].available()
    stop = await plans.ask(shop, None)
    assert stop.reason == "clarify" and "序号" in stop.answer
    assert not shop.action and not shop.cards and not shop.context.previews
    with pytest.raises(ValidationError):
        policy(sku="m1")
    with pytest.raises(ValidationError):
        plans.Position(position=4)


@pytest.mark.anyio
async def test_budgeted_list_keeps_previous_tools_even_if_state_changes_later():
    shop = make_shop()
    tools = dict(shop.tools)
    choice.install(shop, tools)
    shop.context.budget = 4200
    assert not tools["apply_preferences"].available()
    assert (await plans.apply(shop, policy())).reason == "clarify"
    after = dict(shop.tools)
    choice.install(shop, after)
    assert "apply_preferences" not in after and "review_options" in after
    assert not shop.candidates and not shop.cards


@pytest.mark.anyio
async def test_inspection_keeps_positions_on_reverse_order_and_does_not_purchase():
    shop = make_shop()
    data = directory()
    data["groups"].reverse()
    shop.read = AsyncMock(return_value=data)
    stop = await plans.inspect(shop, plans.Position(position=1))
    assert stop.reason == "answered" and shop.cards[0]["sku"] == "m0"
    assert shop.context.recent == ["m0", "m1", "m2"] and shop.context.inspected[0]["sku"] == "m0"
    assert not shop.action and not shop.context.previews


@pytest.mark.anyio
@pytest.mark.parametrize(
    "patch,winner", [({}, "m1"), ({"available": 0}, "m2"), ({"totalFen": 800000}, "m2")]
)
async def test_choose_from_fresh_catalog_and_look_beyond_the_top_tie(patch, winner):
    data = directory(6)
    data["groups"][1]["variants"][0].update(patch)
    async with server(data) as http:
        shop = make_shop(http)
        result = await plans.apply(shop, policy(limits=[dict(field="ram_gb", op="gte", value=16)]))
        assert result.reason == "answered" and shop.cards[0]["sku"] == winner
        assert shop.context.recent == [winner] and not shop.action
        assert shop.context.requirements["filters"][0]["value"] == 16


@pytest.mark.anyio
@pytest.mark.parametrize(
    "options,reason",
    [
        (dict(priorities=[dict(field="ram_gb", direction="max")]), "clarify"),
        (dict(limits=[dict(field="ram_gb", op="gt", value=16)]), "empty"),
        (dict(limits=[dict(field="made_up", op="gte", value=3)]), "clarify"),
        (dict(budget_yuan=3998), "empty"),
    ],
)
async def test_no_winner_on_tie_missing_field_or_empty_pool(options, reason):
    async with server(directory(6)) as http:
        shop = make_shop(http)
        r = await plans.apply(shop, policy(**options))
        assert r.reason == reason and not shop.cards and not shop.action
        assert shop.context.recent == ["m0", "m1", "m2"]


@pytest.mark.anyio
async def test_group_choice_needs_a_tie_breaker_too():
    shop = make_shop()
    shop.read = AsyncMock(return_value=directory())
    await choice.review(shop, choice.Review(scope="original"))
    r = await choice.decide(shop, decision(priorities=[dict(field="ram_gb", direction="max")]))
    assert r.reason == "clarify" and not shop.cards


@pytest.mark.anyio
async def test_partial_catalog_is_not_ranked():
    async with server(directory(13)) as http:
        shop = make_shop(http)
        result = await plans.apply(shop, policy())
        assert isinstance(result, Feedback) and not shop.candidates and not shop.cards


@pytest.mark.parametrize(
    "q,allow",
    [
        ("只出一张商品的加购确认卡让我核对，先不要加购物车。", True),
        ("我核实一下这款的确认卡，生成预览即可，先不要加入购物车。", True),
        ("给我看看第一款的购买预览，先别下单。", True),
        ("只看第一款的确认卡，不要加购。", True),
        ("不要给我生成确认卡，也不要加入购物车。", False),
        ("刚才说要生成预览，先不要加购。", False),
        ("给我加购确认卡，算了，不要加购。", False),
        ("我要第一款，先不要加购物车。", False),
        ("先查库存，不要加购。", False),
        ("只查价格，不要加入购物车。", False),
        ("给我加购预览，不要生成确认卡。", False),
        ("别给我看加购确认卡，先不要加购物车。", False),
    ],
)
def test_show_a_preview_only_when_explicitly_requested(q, allow):
    shop = make_shop()
    shop.question = q
    assert bool(shop.has_purchase_target()) == allow
    assert not shop.action and not shop.context.previews


@pytest.mark.parametrize("label", ["展示顺序", "待用户确认的加购预览"])
def test_memory_representation_cannot_be_returned_to_the_customer(label):
    shop = make_shop()
    assert shop.check_text(label + ' [{"name":"A"}]', None)
    assert not shop.check_text("你希望我按什么顺序展示？", None)
