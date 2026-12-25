"""统一入口的读权限、商品实价与页面上下文。测试不访问外部模型。"""
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from openai.types.chat import ChatCompletionMessage
import json

from app.main import app
from app.runtime.orchestration import run_agent_turn
from app.shopping.schemas import Page, Service
from app.tools.catalog import Shopping
from app.tools.orders import OrderTools

pytestmark = pytest.mark.anyio


def action(name, **args):
    return ChatCompletionMessage(role="assistant", tool_calls=[
        dict(id="act", type="function", function=dict(name=name, arguments=json.dumps(args)))
    ])


@pytest.mark.parametrize("sku,expected", [("a", 1), ("over-budget", 0), ("invented", 0)])
async def test_product_cards(sku, expected):
    def respond(req):
        assert req.url.path == "/api/user/product/storefront" and req.method == "GET"
        variants = [dict(skuId=key, totalFen=price, available=3, attributes={})
                    for key, price in [("a", 599900), ("over-budget", 810000)]]
        return httpx.Response(200, json=dict(code=1, data=dict(groups=[
            dict(model=dict(name="电脑", category="laptop"), variants=variants)])))
    async with httpx.AsyncClient(base_url="http://test", transport=httpx.MockTransport(respond)) as client:
        model = AsyncMock(side_effect=[action("catalog", display_limit=1, budget_yuan=8000),
                                       action("show_products", skus=[sku], explanation="候选机型")])
        if not expected:
            model.side_effect = [action("catalog", display_limit=1, budget_yuan=8000),
                                 action("show_products", skus=[sku]), action("show_products", skus=[]),
                                 ChatCompletionMessage(role="assistant", content="你想优先考虑哪些配置？")]
        result = await run_agent_turn("推荐电脑", OrderTools(None), model,
                                       shopping=Shopping(client, False, None, []))
        assert len(result["products"]) == expected
        if expected:
            assert result["products"][0]["yuan"] == 5999


@pytest.mark.parametrize("topic", ["cart", "refunds", "manage"])
async def test_guest_must_login(topic):
    shop = Shopping(None, False, None, [])
    result = await run_agent_turn("查询", OrderTools(None),
                                   AsyncMock(return_value=action("service", topic=topic)), shopping=shop)
    assert result["stop_reason"] == "invalid_call" and not result["tools"]
    assert (await shop.service(Service(topic=topic))).reason == "login_required"
    result = await run_agent_turn("查询", OrderTools(None),
                                   AsyncMock(return_value=action("request_login")), shopping=shop)
    assert result["action"] == "login" and result["stop_reason"] == "login_required"


async def test_refund_scope_and_cart():
    oid = uuid4()
    def respond(req):
        assert req.method == "GET"
        data = [dict(orderId=str(i), status="REVIEW", amountFen=1200) for i in [oid, uuid4()]]
        if req.url.path.endswith("/cart"):
            data = dict(items=[dict(name="电脑", quantity=1, issue=None)], totalFen=9900)
        return httpx.Response(200, json=dict(code=1, data=data))
    async with httpx.AsyncClient(base_url="http://test", transport=httpx.MockTransport(respond)) as client:
        shop = Shopping(client, True, Page(kind="refund", order_id=oid), [])
        answer = (await shop.service(Service(topic="refunds"))).answer
        assert answer.count("待审核") == 1 and str(oid)[-8:] in answer
        assert "99.00" in (await shop.service(Service(topic="cart"))).answer


async def test_no_client_identity():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/user/agent/chat", json={"question":"查订单", "userId":1})
        assert response.status_code == 422


@pytest.mark.parametrize("position,reason,sku", [
    (1, "preview", "air"), (2, "preview", "f16"), (3, "clarify", None),
    (None, "clarify", None),
])
async def test_purchase_uses_display_order(position, reason, sku):
    from app.shopping.schemas import Purchase
    shop = Shopping(None, False, None, ["air", "f16"])
    shop.read = AsyncMock(return_value={"groups": [
        dict(model=dict(name=s, category="laptop"), variants=[
            dict(skuId=s, totalFen=749900, available=2, attributes={})])
        for s in ("f16", "air")
    ]})
    result = await shop.purchase(Purchase(position=position))
    assert result.reason == reason
    if sku:
        assert shop.cards[0]["sku"] == sku and shop.action == "purchase"
        assert shop.cards[0]["yuan"] == 7499
    else:
        assert not shop.cards and not shop.action


@pytest.mark.parametrize("available", [0, None])
async def test_no_substitution(available):
    from app.shopping.schemas import Purchase
    shop = Shopping(None, True, None, ["a", "b"])
    variants = [dict(skuId="b", totalFen=100, available=3, attributes={})]
    if available is not None:
        variants.append(dict(skuId="a", totalFen=100, available=available, attributes={}))
    shop.read = AsyncMock(return_value={"groups":[dict(
        model=dict(name="电脑", category="laptop"), variants=variants)]})
    result = await shop.purchase(Purchase(position=1))
    assert result.reason in ("empty", "unavailable")
    assert not shop.cards and not shop.action


@pytest.mark.parametrize("limit,distinct,expected", [
    (1, False, ["b2"]), (2, True, ["b2", "a"]), (2, False, ["b2", "b1"]),
    (None, False, ["b2"]), (3, False, ["b2", "b1", "a"]),
])
async def test_display_policy_is_per_search(limit, distinct, expected):
    """展示数、机型去重只作用于本轮。隐藏的候选不能变成下一轮可购买的位置。"""
    from app.shopping.schemas import Search, Selection, Purchase
    groups = [dict(model=dict(id=k, name=k, category="laptop"), variants=[
        dict(skuId=sku, totalFen=10000, available=2, attributes={}) for sku in variants
    ]) for k, variants in [("A", ["a"]), ("B", ["b1","b2"])]]
    shop = Shopping(None, False, None, [])
    shop.read = AsyncMock(return_value={"groups": groups})
    result = await shop.catalog(Search(display_limit=limit, distinct_models=distinct, budget_yuan=4000))
    assert len(result["products"]) == 3
    await shop.select(Selection(skus=["b2","b1","a"]))
    assert [c["sku"] for c in shop.cards] == shop.context.recent == expected
    assert shop.context.seen == (["B", "A"] if "a" in expected else ["B"])
    assert shop.needs() == {"budget_yuan":4000, "category":"laptop"}
    next_turn = Shopping(None, False, None, shop.context.recent)
    next_turn.context = shop.context
    next_turn.read = shop.read
    assert (await next_turn.purchase(Purchase(position=len(expected)+1))).reason == "clarify"
    assert (await next_turn.purchase(Purchase(position=1))).reason == "preview"
    assert next_turn.cards[0]["sku"] == "b2"
    await next_turn.catalog(Search(display_limit=3))
    await next_turn.select(Selection(skus=["a","b1","b2"]))
    assert len(next_turn.cards) == 3


async def test_id_from_catalog_and_ambiguous_category():
    from app.shopping.schemas import Search
    from app.shopping.criteria import category_id
    groups = [dict(model=dict(id="M", name="A", category="laptop"), variants=[
        dict(skuId="a", totalFen=280000, available=2, attributes={"os":"Windows"})])]
    data = dict(categories=[dict(id="laptop", label="笔记本电脑")], groups=groups)
    shop = Shopping(None, False, None, [])
    shop.read = AsyncMock(return_value=data)
    assert (await shop.catalog(Search(display_limit=None, category="laptop", budget_yuan=4000, filters=[dict(field="os",operator="starts_with",value="macOS")]))).reason == "empty"
    # 顾客下一轮明确撤销条件，同一会话启用新的请求级工具。
    previous = shop
    shop = Shopping(None, False, None, [])
    shop.context, shop.read = previous.context, previous.read
    assert (await shop.catalog(Search(display_limit=None, category="笔记本", remove_filters=["os"])))["products"][0]["sku"] == "a"
    assert shop.context.category == "laptop" and shop.context.budget == 4000
    data["categories"].append(dict(id="other", label="笔记本"))
    assert category_id("笔记本", data) is None
    assert (await shop.catalog(Search(display_limit=None, category="未录入"))).reason == "clarify"
    assert not shop.candidates


@pytest.mark.parametrize("recover", [True, False])
async def test_missing_display_repair_once(recover):
    shop = Shopping(None, False, None, [])
    shop.read = AsyncMock(return_value={"groups":[dict(model=dict(name="A", category="laptop"),
        variants=[dict(skuId="a", totalFen=500000, available=1, attributes={})])]})
    wrong = ChatCompletionMessage(role="assistant", content="不可信的自由文本")
    model = AsyncMock(side_effect=[action("catalog", display_limit=1, must="续航12小时"), wrong,
        action("show_products", skus=["a"], unknown=["续航"]) if recover else wrong])
    result = await run_agent_turn("先给一台待验证候选", OrderTools(None), model, shopping=shop)
    assert result["model_calls"] == 3
    assert "不可信" not in result["answer"]
    assert "上次输出未通过校验" in model.call_args.args[0][0]["content"]
    assert shop.read.await_count == 1
    if recover:
        assert "无法核实续航" in result["answer"] and shop.context.recent == ["a"]
    else:
        assert result["stop_reason"] == "clarify" and not result["products"]


async def test_invalid_display_args_reuse_catalog():
    shop = Shopping(None, False, None, [])
    shop.read = AsyncMock(return_value={"groups":[dict(model=dict(name="A", category="laptop"),
        variants=[dict(skuId="a", totalFen=200000, available=1, attributes={})])]})
    model = AsyncMock(side_effect=[
        action("catalog", display_limit=1),
        action("show_products", skus=["a"], focus=["private-invalid-value"]),
        action("show_products", skus=["a"], focus=["price"]),
    ])
    result = await run_agent_turn("推荐一台", OrderTools(None), model, shopping=shop)
    assert result["tools"] == ["catalog", "show_products"] and result["model_calls"] == 3
    assert result["products"][0]["sku"] == "a"
    assert shop.read.await_count == 1
    messages = model.call_args.args[0]
    assert "focus" in messages[0]["content"] and "private-invalid-value" not in str(messages)


@pytest.mark.parametrize("source,position,expected", [
    ("recommendation", 2, "b"), ("inspection", 1, "b"), ("page", None, "c"),
    (None, 1, "a"), (None, 2, "b"), (None, None, None), ("page", 2, None),
    ("inspection", 2, None), ("recommendation", 3, None),
])
async def test_purchase_sources_cannot_replace_each_other(source, position, expected):
    from app.shopping.schemas import Purchase
    shop = Shopping(None, True, Page(kind="product", sku="c"), ["a", "b"])
    shop.context.inspected = [dict(sku="b", name="B")]
    shop.read = AsyncMock(return_value={"groups": [
        dict(model=dict(name=s, category="laptop"), variants=[
            dict(skuId=s, totalFen=500000, available=2, attributes={})])
        for s in ("c", "b", "a")
    ]})
    result = await shop.purchase(Purchase(source=source, position=position))
    if expected:
        assert result.reason == "preview" and shop.context.previews == [expected]
        shop.read.assert_awaited_once_with("product/storefront")
    else:
        assert result.reason == "clarify" and not shop.cards and not shop.context.previews
        shop.read.assert_not_awaited()


async def test_new_recommendation_expires_previous_inspection():
    from app.shopping.schemas import Purchase, Search, Selection
    shop = Shopping(None, True, None, ["a"])
    shop.context.inspected = [dict(sku="a", name="A")]
    shop.read = AsyncMock(return_value={"groups":[dict(model=dict(name="B", category="laptop"), variants=[
        dict(skuId="b", totalFen=100000, available=2, attributes={})])]})
    await shop.catalog(Search(display_limit=1))
    await shop.select(Selection(skus=["b"]))
    assert not shop.context.inspected
    other = Shopping(None, True, None, shop.context.recent)
    other.context = shop.context
    assert (await other.purchase(Purchase(source="inspection"))).code == "no_selection"


async def test_inspection_distinguishes_variants_in_original_order():
    import json
    from app.shopping.schemas import Search, Selection
    shop = Shopping(None, False, None, [])
    variants = [dict(skuId=sku, totalFen=100000, available=2, attributes={"ram_gb": ram})
                for sku, ram in [("a", 16), ("b", 32)]]
    shop.read = AsyncMock(return_value={"groups":[dict(model=dict(name="同一款", category="laptop"), variants=variants)]})
    await shop.catalog(Search(display_limit=2))
    await shop.select(Selection(skus=["b", "a"]))
    shop.recent = list(shop.context.recent)
    result = await shop.catalog(Search(display_limit=1, inspect_only=True))
    assert {c["sku"]: c["recommendation_position"] for c in result["products"]} == {"a": 2, "b": 1}
    assert all("recommendation_position" not in c for c in shop.candidates.values())
    await shop.select(Selection(skus=["a"], focus=["stock"]))
    refs = json.loads(shop.references())
    assert [c["configuration"]["ram_gb"] for c in refs["推荐顺序 recommendation"]] == [32, 16]
    assert refs["最近单独核对 inspection"][0]["configuration"] == {"ram_gb":16}


async def test_repair_cannot_skip_structured_delivery_or_force_purchase():
    from app.model.client import tool_options
    def options(*names):
        return tool_options("deepseek-flash", [{"function":{"name": name}} for name in names])
    repaired = options("prepare_purchase", "show_products")
    assert repaired["tool_choice"] == "required"
    assert repaired["extra_body"]["thinking"]["type"] == "disabled"
    assert "tool_choice" not in options("prepare_purchase")
    assert "tool_choice" not in options("catalog", "show_products", "prepare_purchase")
