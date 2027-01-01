"""同时给两人挑同类商品。模拟选错对象、价格变化和存档失效。"""

from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from app.memory import saved_plan
from app.shopping.schemas import Purchase
from app.tools.catalog import Shopping
from app.tools.memory import PlanMemory
from app.tools.recipients import Picks, scoped_permission

from tests.runtime.test_group_choice import directory
from tests.tools import test_open_planning as base
from tests.tools.test_plan_memory import OWNER

pytestmark = pytest.mark.anyio
memory = base.memory
ME = {"source": "saved", "person": "本人", "reference": "按存档"}
GIFT = {
    "source": "new",
    "person": "妈妈",
    "category": "laptop",
    "field": "price",
    "direction": "min",
    "budget_yuan": 4050,
}


def continued(memory, q):
    old = memory.shop
    shop = Shopping(None, True, None, list(old.context.recent))
    shop.context = old.context
    shop.question = q
    shop.read = AsyncMock(return_value=directory())
    m = PlanMemory(memory.sessions, AsyncMock(return_value=OWNER), shop)
    m.attach()
    return m


async def run(memory, *tasks):
    return await memory.shop.tools["plan_picks"].execute(Picks(tasks=list(tasks)))


async def prepare(memory):
    original = saved_plan.update(memory.sessions, OWNER, operation="save", conditions=base.RULES)
    memory.shop.question = "我按存档挑一台电脑，给妈妈买电脑不用我的存档，4050元内最便宜。"
    result = await run(memory, ME, GIFT)
    assert result.reason == "answered" and [p["sku"] for p in memory.shop.cards] == ["m1", "m0"]
    return original


async def test_isolation_and_switch(memory):
    old = await prepare(memory)
    ctx = memory.shop.context
    assert saved_plan.extract(ctx) == {} and "妈妈" in ctx.recipients
    gift = deepcopy(ctx.recipients["妈妈"])
    memory = continued(memory, "我现在只有4000元，其他条件照旧")
    result = await run(memory, {"person": "本人", "source": "resume", "budget_yuan": 4000})
    assert result.reason == "answered" and memory.shop.cards[0]["sku"] == "m0"
    assert ctx.recipients["妈妈"] == gift and ctx.recipients["本人"]["rules"]["budget_yuan"] == 4000
    assert (
        saved_plan.update(memory.sessions, OWNER) == old and old["version"] not in memory.shop.references()
    )
    # 两个人曾选中同一个 SKU 时，不允许模型任意选定条件生成预览。
    memory = continued(memory, "我要看第一款的加购预览")
    result = await memory.shop.purchase(Purchase(position=1))
    assert result.reason == "clarify" and not ctx.previews


@pytest.mark.parametrize(
    "suffix",
    [
        "算了，我也不要读存档了。",
        "我也撤回授权。",
        "所有人都别查存档",
        "我自己也先别调取存档",
        "我现在收回读取存档的授权。",
        "我收回授权",
        "我拒绝授权",
        "我的授权取消了。",
    ],
)
async def test_cannot_clip_revocation(memory, suffix):
    memory.shop.question = "我按存档挑电脑，给妈妈买电脑不用我的存档。" + suffix
    await run(memory, ME, GIFT)
    memory.get_owner.assert_not_awaited()
    assert not memory.shop.cards


async def test_unrelated_denial_is_scoped():
    q = "我自己的无人机按存档来。另外，我还想单独找一款投影幕布，不按我存档的条件。"
    assert scoped_permission(q, "按存档来", {"另购"})
    assert not scoped_permission(q, "按存档来", set())


async def test_no_read_for_guest_or_third_party(memory):
    memory.shop.question = "请给妈妈按存档挑电脑"
    await run(memory, dict(ME, person="妈妈"))
    memory.get_owner.assert_not_awaited()
    guest = Shopping(None, False, None, [])
    PlanMemory(memory.sessions, memory.get_owner, guest).attach()
    assert "plan_picks" not in guest.tools


async def test_stale_archive_and_rollback(memory):
    old = await prepare(memory)
    original = deepcopy(memory.shop.context)
    saved_plan.update(memory.sessions, OWNER, operation="delete", version=old["version"])
    m = continued(memory, "给妈妈重查，我那份也继续选")
    result = await run(m, {"person": "妈妈", "source": "resume"}, {"person": "本人", "source": "resume"})
    assert result.reason == "clarify" and m.shop.context == original and not m.shop.cards
    other = continued(memory, "妈妈那份再看看")
    assert (await run(other, {"person": "妈妈", "source": "resume"})).reason == "answered"
    other.get_owner.assert_not_awaited()


@pytest.mark.parametrize(
    "phrase,position",
    [
        ("妈妈的先不考虑，给我看看我自己那款的加购预览。", 2),
        ("妈妈那款不要预览，只告诉我价格。", 2),
        ("我自己的那台，给我加购预览", 2),
        ("我要妈妈的预览", 1),
        ("我要看第二款的加购预览", 1),
        ("给个预览", 2),
        ("给我看看款式1的加购预览", 2),
    ],
)
async def test_wrong_preview_is_rejected(memory, phrase, position):
    await prepare(memory)
    m = continued(memory, phrase)
    result = await m.shop.purchase(Purchase(position=position))
    assert result.reason == "clarify" and not m.shop.action and not m.shop.context.previews
    m.shop.read.assert_not_awaited()


@pytest.mark.parametrize("price,ok", [(399900, True), (406000, False)])
async def test_preview_matches_original_budget_and_never_leaks_into_save(memory, price, ok):
    original = await prepare(memory)
    m = continued(memory, "帮我看看妈妈那款的确认卡")
    m.shop.read.return_value["groups"][0]["variants"][0]["totalFen"] = price
    result = await m.shop.purchase(Purchase(position=2))
    assert (result.reason == "preview") == ok
    assert (m.shop.action == "purchase") == ok
    assert saved_plan.extract(m.shop.context) == {}
    assert saved_plan.update(m.sessions, OWNER) == original


async def test_explicit_end_is_not_a_transaction(memory):
    await prepare(memory)
    m = continued(memory, "两款都定了，谢谢。就这样。")
    assert not m.shop.has_purchase_target()


async def test_request_for_original_card_while_picking_two_people(memory):
    plan = saved_plan.update(memory.sessions, OWNER, operation="save", conditions=base.RULES)
    memory.shop.question = "给妈妈选一台，我按存档选另一台，能帮我看看那个方案是什么吗？"
    result = await run(memory, dict(ME, budget_yuan=4300), GIFT)
    assert result.reason == "answered" and len(memory.shop.cards) == 2
    assert memory.card == {"operation": "view", "version": plan["version"], "conditions": base.RULES}
    assert memory.shop.context.recipients["本人"]["rules"]["budget_yuan"] == 4300
    assert saved_plan.update(memory.sessions, OWNER) == plan


async def test_ask_for_missing_new_limit(memory):
    await prepare(memory)
    m = continued(memory, "我自己的超预算了，请按新预算重选，妈妈那款不动")
    before = deepcopy(m.shop.context)
    result = await run(m, {"person": "本人", "source": "resume"})
    assert result.reason == "clarify" and "上限" in result.answer
    assert m.shop.context == before and not m.shop.cards
    m.get_owner.assert_not_awaited()


@pytest.mark.parametrize(
    "q,right",
    [
        ("妈妈那款不要，先预览我的。", 1),
        ("我的先不用，预览妈妈的。", 2),
        ("妈妈那款先不看，给我预览我的那款。", None),
        ("妈妈那款不要，先预览一下。", None),
    ],
)
async def test_negative_mention_does_not_select_recipient(memory, q, right):
    await prepare(memory)
    for position in (1, 2):
        m = continued(memory, q)
        result = await m.shop.purchase(Purchase(position=position))
        if position == right:
            assert result.reason == "preview" and m.shop.action == "purchase"
        else:
            assert result.reason == "clarify" and not m.shop.action and not m.shop.context.previews
            m.shop.read.assert_not_awaited()


@pytest.mark.parametrize("invented", [None, 4050, 4500])
async def test_other_amount_does_not_authorize_my_new_budget(memory, invented):
    await prepare(memory)
    m = continued(memory, "我自己的超预算了，请按新预算重选，妈妈的4050元上限不动")
    before = deepcopy(m.shop.context)
    result = await run(m, {"person": "本人", "source": "resume", "budget_yuan": invented})
    assert result.reason == "clarify" and "上限" in result.answer
    assert m.shop.context == before and not m.shop.cards
    m.get_owner.assert_not_awaited()


async def test_revocation_without_tool_call_disables_later_implicit_resume(memory):
    from app.runtime.orchestration import run_agent_turn
    from app.tools.orders import OrderTools

    from tests.runtime.test_feedback import say

    original = await prepare(memory)
    m = continued(memory, "我收回读取存档授权，先不买。")
    await run_agent_turn(
        m.shop.question,
        OrderTools(None),
        AsyncMock(return_value=say("好的。")),
        context=m.shop.context,
        shopping=m.shop,
    )
    assert set(m.shop.context.recipients) == {"妈妈"}
    m.get_owner.assert_not_awaited()
    later = continued(m, "我的那款再选一次")
    await run(later, {"person": "本人", "source": "resume"})
    later.get_owner.assert_not_awaited()
    assert not later.shop.cards and saved_plan.update(m.sessions, OWNER) == original
