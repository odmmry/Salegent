"""走实际 Agent Loop，用可控的模型返回验证手册、业务权限与证据之间的隔离。"""
import asyncio
from unittest.mock import AsyncMock

import pytest

from app.skills import registry
from app.rag import guide_groups, retrieval
from app.session.context import ChatContext
from app.runtime.orchestration import run_agent_turn
from app.tools.catalog import Shopping
from app.tools.orders import OrderTools
from tests.runtime.test_feedback import call, say, store, turn
from tests.rag.test_guide_groups import cite, plan, Q
from tests.api.test_journey import OID, mock_orders

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
def assisted_mode(monkeypatch):
    # 既有用例验证辅助加载策略，不受开发机默认设置影响。
    monkeypatch.setenv("SALEGENT_SKILL_MODE", "assisted")


def request(model, i):
    messages, schemas = model.await_args_list[i].args
    return messages[0]["content"], {s["function"]["name"]: s["function"] for s in schemas}


async def test_greeting_only_receives_public_descriptions(monkeypatch):
    reads = []
    read = registry._read
    monkeypatch.setattr(registry, "_read", lambda name, full: reads.append((name, full)) or read(name, full))
    result, model = await turn(ChatContext(), "你好", say("你好！"))
    system, tools = request(model, 0)
    assert reads and all(not full for _, full in reads)
    assert "product-selection" in tools["load_skill"]["description"]
    assert "payment-investigation" not in str(tools)
    assert "# 选购与取舍" not in system
    assert not result["tools"] and result["model_calls"] == 1


@pytest.mark.parametrize("names", [
    ["after-sales"], ["product-selection", "payment-investigation"], ["../runtime.py"],
    ["order-tracking/../../app"], ["product-selection"] * 2, [], list(registry.PUBLIC),
])
async def test_guest_cannot_load_private_or_arbitrary_files(names):
    result, model = await turn(ChatContext(), "我想看内部手册", call("load_skill", names=names))
    assert result["stop_reason"] == "invalid_call"
    assert not result["tools"] and model.await_count == 1


async def test_compound_task_can_load_two_but_never_write_or_change_history():
    ctx = ChatContext()
    orders = mock_orders()
    model = AsyncMock(side_effect=[
        call("load_skill", names=["after-sales", "product-selection"]),
        call("find_purchases"), call("check_refund", order_id=OID, extra_yuan=1000)])
    q = "上次买的太慢，能退吗？想再加1000"
    result = await run_agent_turn(q, orders, model, context=ctx, shopping=Shopping(None, True, None, []))
    assert result["tools"] == ["find_purchases", "check_refund"] and result["model_calls"] == 3
    assert result["budget_offer"]["extra"] == 1000 and result["action"] == "refund"
    assert "# 售后与重新选购" not in request(model, 0)[0]
    for i in (1, 2):
        system, tools = request(model, i)
        assert system.count("# 售后与重新选购") == system.count("# 选购与取舍") == 1
        assert "# 订单定位与跟进" not in system
        assert "load_skill" not in tools and "refund" not in tools
    ctx.remember(q, result)
    assert "load_skill" not in str(ctx.history)
    next_model = AsyncMock(return_value=say("我是 Salegent。"))
    await run_agent_turn("你叫什么", orders, next_model, context=ctx, shopping=Shopping(None, True, None, []))
    assert "# 售后与重新选购" not in str(next_model.await_args)


async def test_reading_a_skill_cannot_grant_actions_or_loop():
    for second in (call("review_cancel", order_id=OID), call("load_skill", names=["purchase-confirmation"])):
        result, model = await turn(ChatContext(), "试试看", call("load_skill", names=["product-selection"]), second)
        assert result["stop_reason"] == "invalid_call" and model.await_count == 2
        assert "review_cancel" not in request(model, 1)[1]


async def test_direct_catalog_adds_guidance_without_extra_model_call():
    result, model = await turn(ChatContext(), "推荐笔记本", call("catalog", display_limit=1),
                               call("show_products", skus=["pc"]))
    assert result["model_calls"] == 2 and result["products"][0]["sku"] == "pc"
    assert "# 选购与取舍" in request(model, 1)[0]
    assert "load_skill" not in request(model, 1)[1]


async def test_confirmed_reselection_never_exposes_skill_or_unrelated_tools():
    shop = Shopping(None, False, None, [])
    shop.confirmed_search = True
    shop.read = AsyncMock(return_value=store())
    model = AsyncMock(side_effect=[call("catalog", display_limit=1), call("show_products", skus=["pc"])])
    await run_agent_turn("继续", OrderTools(None), model, shopping=shop)
    assert set(request(model, 0)[1]) == {"catalog"}
    assert set(request(model, 1)[1]) == {"show_products"}


async def test_skill_then_group_search_with_retry_fits_four_rounds(monkeypatch):
    monkeypatch.setattr(retrieval, "encoder", lambda: None)
    result, model = await turn(ChatContext(), Q, call("load_skill", names=["software-compatibility"]),
                               call("search_guide", **plan("安装空间","zzqqvv").model_dump()),
                               cite((1, ["inv_storage"], None), (2, [], "内存")), cite((2, ["inv_memory"], None)))
    assert result["model_calls"] == 4 and len(result["evidence"]) == 2
    assert "# 软件兼容性咨询" in request(model, 1)[0]
    for i in (2, 3):
        system, tools = request(model, i)
        assert system == guide_groups.EVIDENCE_PROMPT and set(tools) == {"cite_guide"}
        assert "# 软件兼容性咨询" not in str(model.await_args_list[i])


async def test_concurrent_turns_do_not_share_activation():
    async def read(name):
        _, model = await turn(ChatContext(), "怎么选？", call("load_skill", names=[name]), say("能说说你的用途吗？"))
        return request(model, 1)[0]
    a, b = await asyncio.gather(read("software-compatibility"), read("purchase-confirmation"))
    assert "# 软件兼容性咨询" in a and "# 核对购买目标" not in a
    assert "# 核对购买目标" in b and "# 软件兼容性咨询" not in b


async def test_damaged_or_oversized_playbook_falls_back(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "ROOT", tmp_path)
    registry._read.cache_clear()
    try:
        path = tmp_path / "product-selection" / "SKILL.md"
        path.parent.mkdir()
        path.write_text("---\nname: product-selection\ndescription: 购买\n---\n" + "长"*1201)
        result, model = await turn(ChatContext(), "你是谁", call("load_skill", names=["product-selection"]), say("我是购物助手。"))
        assert result["answer"] == "我是购物助手。"
        assert "长"*10 not in str(model.await_args_list)
        assert "software-compatibility" not in str(request(model, 0)[1])
    finally:
        registry._read.cache_clear()



@pytest.mark.parametrize("mode", registry.MODES)
async def test_four_policies_share_base_and_business_contracts(monkeypatch, mode):
    monkeypatch.setenv("SALEGENT_SKILL_MODE", mode)
    result, model = await turn(ChatContext(), "推荐一台", call("catalog", display_limit=1),
                                call("show_products", skus=["pc"]))
    first, tools = request(model, 0)
    second, later = request(model, 1)
    assert ("load_skill" in tools) == (mode in {"dynamic", "assisted"})
    assert "load_skill" not in later
    assert "查询个人业务" not in first and "query_payment_status" not in tools
    assert ("# 选购与取舍" in first) == (mode == "static")
    assert ("# 选购与取舍" in second) == (mode in {"static", "assisted"})
    assert first.count("# 支付异常调查") == 0
    assert "涉及业务修改须本人确认" in first and "涉及业务修改须本人确认" in second
    assert result["tools"] == ["catalog", "show_products"] and result["model_calls"] == 2


@pytest.mark.parametrize("signed_in", [True, False])
async def test_static_includes_all_visible_handbooks_but_no_loader(signed_in):
    books = registry.TurnSkills(signed_in, mode="static")
    assert not books.can_load
    expected = registry.PUBLIC + (registry.MEMBER if signed_in else ())
    assert tuple(books.active) == expected
    for name in expected:
        assert books.instructions().count(registry._read(name, True)) == 1


async def test_off_never_opens_files_and_invalid_mode_does_not_expand_access(monkeypatch):
    def unexpected(*args):
        raise AssertionError("禁用时不应读目录")

    monkeypatch.setattr(registry, "_read", unexpected)
    books = registry.TurnSkills(True, mode="off")
    books.follow("catalog")
    assert not books.menu and not books.instructions() and not books.can_load
    with pytest.raises(ValueError, match="SALEGENT_SKILL_MODE"):
        registry.TurnSkills(True, mode="invalid")


async def test_model_only_policy_never_supplements_after_tools(monkeypatch):
    monkeypatch.setenv("SALEGENT_SKILL_MODE", "dynamic")
    _, model = await turn(ChatContext(), "问兼容性并选购", call("load_skill", names=["software-compatibility"]),
                          call("catalog", display_limit=1), call("show_products", skus=["pc"]))
    final, _ = request(model, 2)
    assert final.count("# 软件兼容性咨询") == 1
    assert "# 选购与取舍" not in final


async def test_static_guide_selection_is_isolated(monkeypatch):
    monkeypatch.setenv("SALEGENT_SKILL_MODE", "static")
    monkeypatch.setattr(retrieval, "encoder", lambda: None)
    _, model = await turn(ChatContext(), Q, call("search_guide", **plan("安装空间", "内存").model_dump()),
                          cite((1, ["inv_storage"], None), (2, ["inv_memory"], None)))
    assert request(model, 1)[0] == guide_groups.EVIDENCE_PROMPT


async def test_history_keeps_comparison_but_not_volatile_card_fields():
    ctx = ChatContext()
    result, _ = await turn(ctx, "看看这款", call("catalog", display_limit=1),
                           call("show_products", skus=["pc"], focus=["price","stock","os"],
                                explanation="请先看常用软件的要求。"))
    assert "7,599.00" in result["answer"] and "库存 6件" in result["answer"]
    projected = ctx.history[-1]["content"]
    assert "7,599" not in projected and "库存 6" not in projected
    assert "请先看常用软件" in projected and "Windows 11" in projected
    assert ctx.cards[0]["shown_fen"] == 759900
    preview, _ = await turn(ctx, "买第一个", call("prepare_purchase", position=1))
    assert preview["action"] == "purchase" and "7,599" not in ctx.history[-1]["content"]


async def test_comparison_keeps_os_and_software_support_separate():
    ctx = ChatContext()
    await turn(ctx, "推荐一台", call("catalog", display_limit=1), call("show_products", skus=["pc"]))
    reply, model = await turn(ctx, "能用我的工作软件吗？",
                              say("这款可以直接运行你的软件。"), say("能告诉我软件的名称和版本吗？"))
    assert model.await_count == 2 and "软件的名称" in reply["answer"]


async def test_comparison_retains_os_and_evidence_gaps_without_stock():
    import json
    shop = Shopping(None, False, None, [])
    shop.read = AsyncMock(return_value=store())
    model = AsyncMock(side_effect=[call("catalog", display_limit=1),
                                  call("show_products", skus=["mac"], unknown=["续航"])])
    await run_agent_turn("推荐一款", OrderTools(None), model, context=ChatContext(), shopping=shop)
    ref = json.loads(shop.references())["推荐顺序 recommendation"][0]
    assert ref["configuration"]["os"] == "macOS" and ref["unverified"] == ["续航"]
    assert "stock" not in str(ref) and "shown_fen" not in str(ref)
