"""300 个可重复的脚本场景。替换模型和商城，实际运行工具调度、会话状态、数据绑定和结果校验。"""
import json
from unittest.mock import AsyncMock

import pytest
from openai.types.chat import ChatCompletionMessage

from app.session.context import ChatContext
from app.runtime.orchestration import run_agent_turn
from app.tools.catalog import Shopping
from app.runtime.tool_result import Stop
from app.tools.orders import OrderTools

pytestmark = pytest.mark.anyio


def call(name, **args):
    return ChatCompletionMessage(role="assistant", tool_calls=[
        dict(id="step", type="function", function=dict(name=name, arguments=json.dumps(args)))])


def say(text):
    return ChatCompletionMessage(role="assistant", content=text)


def catalog(i):
    return dict(groups=[
        dict(model=dict(name=f"机型{sku}", category="laptop"), variants=[
            dict(skuId=sku, totalFen=500000 + i * 101 + j, available=i + j + 1,
                 attributes=dict(os=os, ram_gb=16))])
        for j, (sku, os) in enumerate([("mac", "macOS"), ("pc", "Windows 11")])])


async def turn(ctx, data, question, *responses, signed=False):
    shop = Shopping(None, signed, None, list(ctx.recent))
    shop.read = AsyncMock(return_value=data)
    model = AsyncMock(side_effect=responses)
    orders = AsyncMock(spec=OrderTools)
    result = await run_agent_turn(question, orders, model, context=ctx, shopping=shop)
    ctx.remember(question, result)
    steps = model.call_args_list
    menus = [{t["function"]["name"] for t in step.args[1]} for step in steps]
    observations = [json.loads(step.args[0][-1]["content"]) for step in steps
                    if step.args[0][-1]["role"] == "tool"]
    assert not orders.mock_calls
    return result, menus, observations


@pytest.mark.parametrize("i", range(50))
async def test_bind_after_sort_and_duplicate_removal(i):
    skus = ["pc", "mac"] if i % 2 else ["mac", "pc"]
    data = catalog(i)
    r, menus, _ = await turn(ChatContext(), data, "比较这两台的价格和库存",
        call("catalog", display_limit=2),
        call("show_products", skus=[skus[0], *skus], focus=["os"],
             explanation="建议先核对系统。\n{{product_1.stock}}和{{product_2.price}}。"))
    assert "show_products" not in menus[0] and "show_products" in menus[1]
    assert "prepare_purchase" not in menus[1]
    refs = {f["ref"]: f for f in r["fact_refs"]}
    assert [p["sku"] for p in r["products"]] == skus
    assert refs["product_1.stock"]["sku"] == skus[0]
    assert refs["product_2.price"]["sku"] == skus[1]
    assert f"库存 {i+1+(skus[0]=='pc')}件" in r["answer"]
    assert f"价格 {(500000+i*101+(skus[1]=='pc'))/100:,.2f}元" in r["answer"]
    assert "建议先核对系统" in r["answer"] and "{{" not in r["answer"]


@pytest.mark.parametrize("i", range(50))
async def test_switch_without_losing_budget(i):
    ctx = ChatContext()
    start, end = ("macOS", "pc") if i % 2 else ("Windows", "mac")
    await turn(ctx, catalog(i), f"要{start}，预算{6000+i}",
               call("catalog", display_limit=1, filters=[dict(field="os",operator="starts_with",value=start)], budget_yuan=6000+i),
               call("show_products", skus=["mac" if end == "pc" else "pc"]))
    r, _, obs = await turn(ctx, catalog(i+1), f"那不要{start}了",
        call("catalog", display_limit=1, filters=[dict(field="os",operator="not_starts_with",value=start)]), call("show_products", skus=[end]))
    assert ctx.budget == 6000+i and ctx.recent == [end]
    assert [p["sku"] for p in obs[0]["data"]["products"]] == [end]
    assert r["products"][0]["stock"] == i + 2 + (end == "pc")


@pytest.mark.parametrize("i", range(30))
async def test_resume_after_interruption_and_refresh(i):
    ctx = ChatContext()
    await turn(ctx, catalog(i), "比较一下", call("catalog", display_limit=2),
               call("show_products", skus=["pc", "mac"]))
    await turn(ctx, catalog(i), "你叫什么？", say("我是 Salegent 购物助手。"))
    pos = i % 2 + 1
    r, menus, _ = await turn(ctx, catalog(i+5), f"选第{pos}个", call("prepare_purchase", position=pos))
    assert "prepare_purchase" in menus[0] and r["action"] == "purchase"
    assert r["products"][0]["sku"] == ["pc", "mac"][pos-1]
    assert r["products"][0]["stock"] == i+6+(pos == 1)


@pytest.mark.parametrize("i", range(30))
async def test_missing_choice_never_guesses(i):
    ctx = ChatContext(recent=[f"p{i}", f"q{i}"])
    r, _, obs = await turn(ctx, catalog(i), "帮我买", call("prepare_purchase"),
                           say("你想选哪一款？"))
    assert obs[0]["status"] == "MISSING_INFORMATION" and obs[0]["issue"] == "missing_position"
    assert not r["action"] and not ctx.previews and "哪一款" in r["answer"]


@pytest.mark.parametrize("i", range(50))
async def test_fake_stock_and_invalid_references(i):
    bad = ["{{product_2.stock}}", "{{product_1.__class__}}", "{{product_1.price + 1}}",
           "{{product_0.stock}}", "{{product_1.secret}}"][i%5]
    r, _, _ = await turn(ChatContext(recent=["pc"]), catalog(i), f"还剩{100+i}件？",
        say(f"库存是{100+i}件。"), call("catalog", display_limit=1, inspect_only=True),
        call("show_products", skus=["pc"], focus=["stock"], explanation="随便买。"+bad))
    assert f"库存 {i+2}件" in r["answer"] and f"{100+i}件" not in r["answer"]
    assert "随便买" not in r["answer"] and "{" not in r["answer"]
    assert [f["ref"] for f in r["fact_refs"]] == ["product_1.stock"]


@pytest.mark.parametrize("i", range(30))
async def test_outage_never_becomes_delisted(i):
    ctx = ChatContext(recent=[f"p{i}"], budget=7000+i)
    action = call("prepare_purchase", position=1) if i%2 else call("catalog", display_limit=1)
    r, _, obs = await turn(ctx, Stop("unavailable"), "再核实一下", action,
                           say("暂时无法读取目录，稍后再核对。"))
    assert obs[0]["status"] == "UNAVAILABLE" and obs[0]["issue"] == "store_unavailable"
    assert not r["products"] and "下架" not in r["answer"] and not ctx.previews


@pytest.mark.parametrize("i", range(30))
async def test_private_calls_hidden_and_rejected(i):
    action = [call("get_fulfillment", order_id=f"00000000-0000-4000-a000-{i:012}"),
              call("list_my_orders", day=f"2026-01-{i+1:02}"),
              call("service", topic="refunds")][i%3]
    r, menus, _ = await turn(ChatContext(), catalog(i), "查询我的订单", action)
    assert "request_login" in menus[0] and not menus[0] & {"get_fulfillment", "list_my_orders", "service"}
    assert r["stop_reason"] == "invalid_call" and not r["tools"]


@pytest.mark.parametrize("i", range(30))
async def test_no_results_cannot_raise_budget(i):
    ctx = ChatContext()
    r, menus, obs = await turn(ctx, catalog(i), f"最多{4000+i}元",
        call("catalog", display_limit=1, budget_yuan=4000+i),
        call("catalog", display_limit=1, budget_yuan=6000+i), say("可以调整预算吗？"), signed=True)
    assert "service" in menus[0] and "request_login" not in menus[0] and "get_fulfillment" not in menus[0]
    assert [o["status"] for o in obs] == ["NO_MATCH", "CONFLICT"]
    assert ctx.budget == 4000+i and not r["products"]


async def test_ranked_cards_correct_reversed_tool_call_and_bind_the_next_purchase():
    ctx = ChatContext()
    data = catalog(1)
    for group, weight in zip(data["groups"], (2000, 1250)):
        group["variants"][0]["attributes"]["weight_g"] = weight
    result, _, observations = await turn(
        ctx, data, "我想买笔记本，按重量从轻到重给我两款",
        call("catalog", category="laptop", display_limit=2, rank_quote="按重量从轻到重",
             preferences=[dict(field="weight_g", direction="min")]),
        call("show_products", skus=["mac", "pc"]),
        call("show_products", skus=["pc", "mac"]),
    )
    assert observations[1]["issue"] == "invalid_selection"
    assert result["ranking"]["comparable"] == 2
    assert [p["sku"] for p in result["products"]] == ctx.recent == ["pc", "mac"]
    assert "1250" in result["answer"].replace(",", "")
    preview, _, _ = await turn(ctx, data, "买第一款", call("prepare_purchase", position=1))
    assert preview["action"] == "purchase" and preview["products"][0]["sku"] == "pc"
    assert "ranking" not in preview


async def test_same_price_spec_change_is_visible_before_cart_confirmation():
    ctx = ChatContext()
    data = catalog(7)
    data["groups"][0]["model"]["contentVersion"] = 3
    await turn(ctx, data, "推荐一款笔记本", call("catalog", display_limit=1), call("show_products", skus=["mac"]))
    data["groups"][0]["model"]["contentVersion"] = 4
    data["groups"][0]["variants"][0]["attributes"]["ram_gb"] = 8
    result, _, _ = await turn(ctx, data, "买第一款", call("prepare_purchase", position=1))
    assert result["action"] == "purchase"
    assert "内存从 16GB 变为 8GB" in result["answer"]
    assert result["products"][0]["content_version"] == 4
    assert "价格已从" not in result["answer"]
