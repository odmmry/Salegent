"""用脚本化模型注入错误、验证下一步实际收到的观察与顾客最终看到的事实。"""
import json
from unittest.mock import AsyncMock

from openai.types.chat import ChatCompletionMessage
import pytest

from app.rag import retrieval
from app.session.context import ChatContext
from app.runtime.orchestration import run_agent_turn
from app.tools.catalog import Shopping
from app.tools.orders import OrderTools

pytestmark = pytest.mark.anyio


def call(name, **args):
    return ChatCompletionMessage(role="assistant", tool_calls=[
        dict(id="step", type="function", function=dict(name=name, arguments=json.dumps(args)))])


def say(text):
    return ChatCompletionMessage(role="assistant", content=text)


def store(stock=6):
    variants = [
        ("mac", "macOS", 16), ("pc", "Windows 11 Pro", 16),
        ("old", "Windows 10 Home", 16), ("small", "Windows 11", 8),
    ]
    return {"groups":[dict(model=dict(name=sku, category="laptop"), variants=[
        dict(skuId=sku, totalFen=759900, available=stock, attributes=dict(os=system, ram_gb=ram))])
        for sku,system,ram in variants]}


async def turn(ctx, q, *outputs, stock=6):
    shop = Shopping(None, False, None, list(ctx.recent))
    shop.read = AsyncMock(return_value=store(stock))
    model = AsyncMock(side_effect=outputs)
    answer = await run_agent_turn(q, OrderTools(None), model, context=ctx, shopping=shop)
    ctx.remember(q, answer)
    return answer, model


def observation(model, n=-1):
    return json.loads(model.call_args_list[n].args[0][-1]["content"])


async def test_resume_old_client_requirement_without_plugin():
    ctx = ChatContext(budget=8000, category="laptop", requirements={
        "os_family":"macOS", "software":{"product":"SOLIDWORKS","year":2026}})
    first, model = await turn(ctx, "那给我推荐一款吧", call("catalog", display_limit=1),
                              say("本机建模需要核对系统。要保留对 Mac 的要求吗？"))
    assert observation(model)["issue"] == "software_no_match"
    assert first["stop_reason"] == "clarify" and "插件" not in first["answer"]
    second, model = await turn(ctx, "那不要 mac 了", call("catalog", display_limit=1, filters=[dict(field="os",operator="not_starts_with",value="macOS")]),
                               call("show_products", skus=["pc"], explanation="考虑到你需要在本机建模，建议先看这款。"))
    assert [p["sku"] for p in observation(model)["data"]["products"]] == ["pc"]
    assert "在本机建模" in second["answer"] and "驱动认证" in second["answer"]
    assert "插件" not in second["answer"] and ctx.budget == 8000 and ctx.recent == ["pc"]
    assert ctx.requirements["software"]["year"] == 2026 and "os_family" not in ctx.requirements
    assert {f["id"] for f in second["evidence"]} >= {"sw_windows", "sw_memory"}
    preview, _ = await turn(ctx, "要这款", call("prepare_purchase", position=1))
    assert preview["action"] == "purchase" and ctx.previews == ["pc"]
    sold, model = await turn(ctx, "再核对一次", call("prepare_purchase", position=1),
                             say("刚才的配置暂时缺货，要看相同预算的别款吗？"), stock=0)
    assert observation(model)["issue"] == "out_of_stock"
    assert not sold["products"] and not ctx.previews and not sold["action"]


async def test_cannot_relax_budget_until_user_changes_it():
    ctx = ChatContext()
    r, model = await turn(ctx, "只要四千以内", call("catalog", budget_yuan=4000, display_limit=1),
                          call("catalog", budget_yuan=8000, display_limit=1), say("当前预算没有合适的配置。"))
    assert observation(model, 1)["issue"] == "no_matches"
    assert observation(model)["issue"] == "needs_permission" and ctx.budget == 4000 and not r["products"]
    r, _ = await turn(ctx, "那就八千", call("catalog", budget_yuan=8000, display_limit=1),
                      call("show_products", skus=["pc"]))
    assert ctx.budget == 8000 and r["products"][0]["sku"] == "pc"


async def test_inventory_is_bound_to_the_verified_sku():
    r, model = await turn(ChatContext(recent=["pc"]), "还剩12件吗？", say("是的，库存是12件。"),
                          call("catalog", display_limit=1, inspect_only=True),
                          call("show_products", skus=["pc"], focus=["stock", "price"],
                               explanation="建议先看这款。库存十二件，售价1元。已经加购成功。"))
    assert r["products"][0]["stock"] == 6 and "库存 6件" in r["answer"]
    assert "建议先看这款" in r["answer"] and "7,599.00" in r["answer"]
    assert not any(word in r["answer"] for word in ("12件", "十二", "1元", "加购"))
    assert "上次输出未通过校验" in model.call_args_list[1].args[0][0]["content"]


@pytest.mark.parametrize("claim", ["已加入购物车", "已付款并发货", "库存还有１２台", "只需5999元", "已退款"])
async def test_failed_repair_does_not_publish_claim(claim):
    r, _ = await turn(ChatContext(), "帮我确认一下", say(claim), say(claim))
    assert r["model_calls"] == 2 and claim not in r["answer"] and not r["action"]


async def test_no_citation_returns_to_model_without_inventing_support(monkeypatch):
    monkeypatch.setattr(retrieval, "encoder", lambda: None)
    r, model = await turn(ChatContext(), "Inventor 2026 能安装未知插件吗？",
                          call("search_guide", product="Inventor", release="2026", query="安装"),
                          call("cite_guide", ids=[]), say("可以运行该插件。"),
                          say("资料无法核实这个插件。你有插件的完整名称吗？"))
    assert observation(model)["issue"] == "no_reference"
    assert len(model.call_args.args[1]) > 1
    messages = model.call_args.args[0]
    observations = [json.loads(m["content"])["data"] for m in messages if m["role"] == "tool"]
    assert observations and all(o["passage_count"] == 0 and o["passages"] == [] for o in observations)
    assert all(o == {"cited": 0, "passage_count": 0, "passages": []} for o in observations[:-1])
    assert r["stop_reason"] == "clarify" and not r.get("evidence") and "无法核实" in r["answer"]


async def test_multiple_orders_do_not_choose_for_customer():
    orders = AsyncMock()
    orders.list_my_orders.return_value = dict(orders=[dict(private="secret")] * 2)
    model = AsyncMock(side_effect=[call("list_my_orders", day="2026-12-03"), say("当天有多笔订单，请提供要查的订单号。")])
    r = await run_agent_turn("查十二月三号的物流", orders, model, shopping=Shopping(None, True, None, []))
    assert observation(model) == dict(status="MISSING_INFORMATION", issue="ambiguous_order", data=dict(count=2, day="2026-12-03"))
    assert r["stop_reason"] == "clarify"
    orders.get_fulfillment.assert_not_called()


async def test_scope_hint_redirects_other_plugins_to_guide(monkeypatch):
    monkeypatch.setattr(retrieval, "encoder", lambda: None)
    r, model = await turn(ChatContext(), "Inventor 2026 有 GearTestX 插件吗？",
                          call("check_software", product="Inventor", year=2026, feature="GearTestX"),
                          call("search_guide", product="Inventor", release="2026", query="GearTestX 插件安装"),
                          call("cite_guide", ids=[]), say("安装说明里没找到 GearTestX 的依据，无法核实。"))
    assert observation(model, 1)["data"]["next_tool"] == "search_guide"
    assert r["model_calls"] == 4 and not r.get("evidence") and "GearTestX" in r["answer"]


@pytest.mark.parametrize("question, spec, reply", [
    ("AutoCAD 2024 VBA 能否运行？", dict(year=2024), "未查到该版本的说明，这不代表不支持。"),
    ("AutoCAD VBA 能否运行？", {}, "你现在用的是哪个版本？"),
])
async def test_no_false_positive_on_uncertainty(question, spec, reply):
    result, model = await turn(ChatContext(), question,
        call("check_software", product="AutoCAD", feature="VBA", platform="Windows", **spec), say(reply))
    assert result["answer"] == reply and result["stop_reason"] == "clarify"
    assert observation(model)["issue"] == ("interface_unverified" if spec else "missing_interface")


async def test_excluded_interface_has_authoritative_fact_and_dynamic_followup():
    ctx = ChatContext(budget=8000, requirements={"os_family":"macOS"})
    spec = dict(product="AutoCAD", year=2026, feature="VBA")
    r, _ = await turn(ctx, "本机必须跑 VBA", call("catalog", software=spec, display_limit=1),
                      say("当前系统不支持这项接口。你能在机房完成宏作业吗？"))
    assert "机房" in r["answer"] and "不支持 VBA 接口" in r["answer"]
    assert not r["products"] and r["evidence"][0]["status"] == "BLOCKED"


async def test_no_match_can_be_followed_by_another_read():
    ctx = ChatContext()
    r, model = await turn(ctx, "两千以内的笔记本有吗，另外 Mac 能用 AutoCAD 2026 VBA 吗？",
                          call("catalog", budget_yuan=2000, display_limit=1),
                          call("check_software", product="AutoCAD", platform="macOS", year=2026, feature="VBA"),
                          say("预算内还没找到合适的机型，是否考虑其他配置？"))
    assert observation(model, 1)["issue"] == "no_matches"
    assert r["tools"] == ["catalog","check_software"] and "不支持 VBA" in r["answer"]


async def test_verified_fact_does_not_end_a_recommendation():
    spec = dict(product="AutoCAD", year=2026, feature="VBA")
    result, model = await turn(ChatContext(), "本机必须用 AutoCAD 2026 VBA，八千以内推荐笔记本",
                               call("check_software", platform="Windows", **spec),
                               call("catalog", software=spec, display_limit=1, budget_yuan=8000),
                               call("show_products", skus=["pc"]))
    assert observation(model, 1)["data"]["status"] == "INTERFACE_SUPPORTED"
    assert result["products"][0]["sku"] == "pc" and "支持 VBA" in result["answer"]


async def test_after_citation_mode_is_retained_only_within_this_turn():
    from app.model.client import tool_options
    tools = [{"function":{"name":"catalog"}}]
    opts = tool_options("deepseek-flash", tools, after_citation=True)
    assert opts["extra_body"]["thinking"]["type"] == "disabled" and "tool_choice" not in opts
    assert tool_options("other", tools, after_citation=True) == {"tools":tools}
    assert tool_options("deepseek-flash", tools) == {"tools":tools}


async def test_user_moves_required_software_to_lab_after_conflict():
    ctx = ChatContext()
    spec = dict(product="AutoCAD", year=2026, feature="VBA")
    conflict, _ = await turn(ctx, "只要 Mac，八千内，本机要用 AutoCAD 2026 VBA，选台笔记本",
                             call("catalog", display_limit=1, software=spec, filters=[dict(field="os",operator="starts_with",value="macOS")],
                                  budget_yuan=8000, category="laptop"),
                             say("学校有机房可以完成宏作业吗？"))
    assert not conflict["products"] and ctx.requirements["software"] == spec
    resumed, _ = await turn(ctx, "可以用机房，其他条件不改", call("catalog", display_limit=1, clear=["software"]),
                            call("show_products", skus=["mac"]))
    assert [p["sku"] for p in resumed["products"]] == ["mac"]
    assert ctx.budget == 8000 and ctx.category == "laptop" and ctx.requirements == {"filters":[dict(field="os",operator="starts_with",value="macOS")]}
    assert not resumed.get("evidence")


async def test_card_tool_is_exposed_only_when_there_is_a_selection():
    def names(model, i):
        return {s["function"]["name"] for s in model.call_args_list[i].args[1]}
    ctx = ChatContext()
    _, model = await turn(ctx, "四千内的 Mac", call("catalog", budget_yuan=4000, filters=[dict(field="os",operator="starts_with",value="macOS")], display_limit=1),
                          say("预算内暂时没有合适的机型，要考虑其他系统吗？"))
    assert "show_products" not in names(model, 0) | names(model, 1)
    _, model = await turn(ctx, "提高到八千", call("catalog", budget_yuan=8000, display_limit=1),
                          call("show_products", skus=["mac"]))
    assert "show_products" not in names(model, 0) and "show_products" in names(model, 1)


async def test_recheck_preserves_original_selection_and_reloads_price():
    # 先显示 pc、mac，商城目录返回顺序却是 mac、pc。预览仍应选原卡片第二个。
    ctx = ChatContext(recent=["pc", "mac"])
    shop = Shopping(None, False, None, list(ctx.recent))
    updated = store(stock=3)
    updated["groups"][0]["variants"][0]["totalFen"] = 700000
    shop.read = AsyncMock(side_effect=[store(), updated])
    model = AsyncMock(side_effect=[call("catalog", inspect_only=True, display_limit=None),
                                  call("prepare_purchase", position=2)])
    result = await run_agent_turn("继续选第二台", OrderTools(None), model, context=ctx, shopping=shop)
    assert "prepare_purchase" in {s["function"]["name"] for s in model.call_args.args[1]}
    assert result["action"] == "purchase" and ctx.previews == ["mac"]
    card, = result["products"]
    assert card["sku"] == "mac" and card["stock"] == 3 and card["yuan"] == 7000


async def test_replacement_candidates_do_not_enable_purchase_of_old_card():
    r, model = await turn(ChatContext(recent=["mac"]), "换款", call("catalog", display_limit=1),
                          call("prepare_purchase", position=1))
    assert "prepare_purchase" not in {s["function"]["name"] for s in model.call_args.args[1]}
    assert r["stop_reason"] == "invalid_call" and not r["action"]


async def test_soft_preference_preserves_eligible_options_and_traces_filter_counts(monkeypatch):
    from app.infrastructure import observability
    events = []
    monkeypatch.setattr(observability, "event", lambda event, **kw: events.append((event, kw)))
    ctx = ChatContext(budget=8000, category="laptop")
    r, _ = await turn(ctx, "倾向 Mac，必须用本机建模",
                      call("catalog", display_limit=1, prefer="Mac",
                           software={"product":"SOLIDWORKS", "year":2026}),
                      call("show_products", skus=["pc"]))
    assert r["products"][0]["sku"] == "pc" and ctx.requirements["prefer"] == "Mac"
    row = next(fields for event, fields in events if event == "catalog_filtered")
    assert row["attribute_count"]==0 and row["software_check"]
    assert row["before_software"] == 4 and row["candidates"] == 1
    assert "prefer" not in row


async def test_catalog_saves_the_change_without_a_second_update_before_display():
    ctx = ChatContext()
    result, model = await turn(ctx, "预算改成八千，给我挑台电脑",
                               call("catalog", budget_yuan=8000, display_limit=1),
                               call("show_products", skus=["pc"]))
    def names(mock, index):
        return {tool["function"]["name"] for tool in mock.call_args_list[index].args[1]}
    assert "update_needs" in names(model,0)
    assert "update_needs" not in names(model,1) and "show_products" in names(model,1)
    assert result["products"][0]["sku"]=="pc" and ctx.budget==8000
    _, next_model = await turn(ctx,"先改到七千，不用推荐",call("update_needs",budget_yuan=7000),say("已记下。"))
    assert "update_needs" in names(next_model,0) and ctx.budget==7000


@pytest.mark.parametrize("question", [
    "第二台还有库存吗", "只查第一款价格", "看看第二个商品卡", "先不买，看看现货",
])
async def test_stock_request_only_exposes_read_only_delivery(question):
    ctx = ChatContext(recent=["pc", "mac"])
    result, model = await turn(ctx, question,
        call("catalog", display_limit=1, inspect_only=True), say("给你看看。"),
        call("show_products", skus=["mac"], focus=["stock"]))
    for entry in model.call_args_list:
        assert "prepare_purchase" not in {t["function"]["name"] for t in entry.args[1]}
    assert not result["action"] and not ctx.previews
    assert [t["function"]["name"] for t in model.call_args.args[1]] == ["show_products"]


@pytest.mark.parametrize("question", ["如果有库存就帮我加购第一台", "我不买第二台了，就买第一台"])
async def test_explicit_purchase_can_still_include_stock_check(question):
    result, _ = await turn(ChatContext(recent=["pc", "mac"]), question,
                           call("prepare_purchase", position=1))
    assert result["action"] == "purchase" and result["stop_reason"] == "preview"
