"""验证修订只能生成待确认快照，改错对象或旧版本不能悄悄生效。"""

from copy import deepcopy

import pytest
from app.memory import saved_plan
from app.session.store import StaleSession
from app.tools.memory import MemoryRequest
from app.tools.revision import Revision

from tests.tools import test_open_planning as base
from tests.tools.test_plan_memory import OWNER
from tests.tools.test_recipients import continued, prepare, run

memory = base.memory
pytestmark = pytest.mark.anyio


async def revise(m, q, **fields):
    m.shop.question = q
    return await m.shop.tools["revise_plan"].execute(Revision(reference=q, **fields))


def seed(m, conditions):
    return saved_plan.update(m.sessions, OWNER, operation="save", conditions=conditions)


async def test_patch_preview_and_double_confirmation(memory):
    original = seed(memory, base.RULES)
    result = await revise(
        memory, "以前存档里预算记错了，改成4050元并保存，其他条件不动", budget_yuan=4050, preview_save=True
    )
    assert result.reason == "preview" and memory.shop.cards[0]["sku"] == "m0"
    assert memory.card["conditions"] == base.RULES and memory.card["changed"] == ["budget_yuan"]
    assert saved_plan.update(memory.sessions, OWNER) == original
    actual = saved_plan.extract(memory.shop.context)
    assert actual == dict(base.RULES, budget_yuan=4050)
    saved_plan.update(
        memory.sessions, OWNER, operation="save", version=original["version"], conditions=actual
    )
    with pytest.raises(StaleSession):
        saved_plan.update(
            memory.sessions, OWNER, operation="save", version=original["version"], conditions=base.RULES
        )


async def test_missing_cap_then_minimal_reply(memory):
    rules = {k: v for k, v in base.RULES.items() if k != "budget_yuan"}
    before = seed(memory, rules)
    result = await revise(
        memory, "按存档的预算和内存挑一款，缺的补齐并保存", require_budget=True, preview_save=True
    )
    assert "预算" in result.answer and result.reason == "clarify" and not memory.shop.cards
    memory.shop.read.assert_not_awaited()
    m = continued(memory, "4100元")
    result = await revise(m, "4100元", budget_yuan=4100)
    assert result.reason == "preview" and m.card["version"] == before["version"]
    assert not m.shop.context.pending_plan and m.shop.cards[0]["sku"] == "m1"
    assert saved_plan.extract(m.shop.context) == dict(rules, budget_yuan=4100)


async def test_pending_cannot_cross_version(memory):
    old = seed(memory, {"category": "laptop", "preferences": base.RULES["preferences"]})
    await revise(memory, "按存档里的预算选", require_budget=True)
    saved_plan.update(
        memory.sessions, OWNER, operation="save", version=old["version"], conditions=base.RULES
    )
    m = continued(memory, "4000元")
    result = await revise(m, "4000元", budget_yuan=4000)
    assert result.reason == "clarify" and not m.shop.context.pending_plan and not m.card
    m.shop.read.assert_not_awaited()


async def test_attribute_patch_preserves_other_bound(memory):
    low = {"field": "ram_gb", "operator": "gte", "value": 8}
    high = {"field": "ram_gb", "operator": "lte", "value": 32}
    original = seed(memory, dict(base.RULES, filters=[low, high]))
    result = await revise(
        memory,
        "存档中内存上限纠正为16，保留原下限并保存",
        field="ram_gb",
        operator="lte",
        value=16,
        preview_save=True,
    )
    assert result.reason == "preview" and memory.card["changed"] == ["filters"]
    assert saved_plan.extract(memory.shop.context) == dict(base.RULES, filters=[low, dict(high, value=16)])
    assert saved_plan.update(memory.sessions, OWNER) == original


async def test_temporary_revise_is_not_a_save(memory):
    old = seed(memory, base.RULES)
    result = await revise(memory, "按存档挑，临时改为4100，别存", budget_yuan=4100, preview_save=True)
    assert result.reason == "answered" and memory.card["operation"] == "apply"
    assert saved_plan.update(memory.sessions, OWNER) == old


@pytest.mark.parametrize(
    "q",
    ["禁止读取我的存档，预算4000", "不要查存档，就说4000元", "撤回授权，存档4000", "我想随便挑一台4000的"],
)
async def test_no_permission(memory, q):
    await revise(memory, q, budget_yuan=4000, preview_save=True)
    memory.get_owner.assert_not_awaited()
    assert not memory.card and not memory.shop.cards


@pytest.mark.parametrize(
    "q",
    [
        "现在预算变了，原来4500元不合适，新上限还没想好。",
        "我预算改成四千元",
        "刚说4500不对，实际预算改成4000元",
    ],
)
async def test_do_not_reuse_old_amount(memory, q):
    await prepare(memory)
    m = continued(memory, q)
    before = deepcopy(m.shop.context)
    result = await run(m, {"person": "本人", "source": "resume", "budget_yuan": 4500})
    assert result.reason == "clarify" and not m.shop.cards and m.shop.context == before


async def test_change_order_keep_budget(memory):
    await prepare(memory)
    m = continued(memory, "妈妈改成内存越大越好，同内存选便宜，预算照旧")
    result = await run(
        m,
        {
            "person": "妈妈",
            "source": "resume",
            "field": "ram_gb",
            "direction": "max",
            "cheaper_on_tie": True,
        },
    )
    assert result.reason == "answered" and m.shop.cards[0]["sku"] == "m0"
    assert m.shop.context.recipients["妈妈"]["rules"] == dict(base.RULES, budget_yuan=4050)


async def test_save_mine_only(memory):
    old = await prepare(memory)
    m = continued(memory, "我的预算变了，改成4000元")
    await run(m, {"person": "本人", "source": "resume", "budget_yuan": 4000})
    m = continued(m, "把我刚确认的4000元长期保存，妈妈的别存")
    result = await m.manage(MemoryRequest(action="save"))
    assert result.reason == "preview" and saved_plan.extract(m.shop.context) == dict(
        base.RULES, budget_yuan=4000
    )
    assert m.shop.context.recipients["妈妈"]["rules"]["budget_yuan"] == 4050
    assert saved_plan.update(m.sessions, OWNER) == old


@pytest.mark.parametrize(
    "q",
    [
        "请勿读取我的存档，这次给弟弟买电脑",
        "帮我改一下收货地址",
        "用弟弟的存档来选",
        "请勿动用我的档案给朋友选",
    ],
)
async def test_reject_unrelated_subject(memory, q):
    await revise(memory, q)
    memory.get_owner.assert_not_awaited()
    assert not memory.card


@pytest.mark.parametrize(
    "q,amount",
    [
        ("预算按原存档不变，只把内存上限改成16GB并长期保存", 16),
        ("存档的上限改为3千元并保存", 3),
        ("存档预算不是4000，是4200元", 4000),
    ],
)
async def test_spec_old_number_or_magnitude_is_not_yuan(memory, q, amount):
    old = seed(memory, base.RULES)
    res = await revise(memory, q, budget_yuan=amount, recommend=False, preview_save=True)
    assert (
        res.reason == "clarify" and memory.card is None and saved_plan.update(memory.sessions, OWNER) == old
    )


async def test_asking_for_a_relative_cancels_pending_save(memory):
    seed(memory, {"category": "laptop", "preferences": base.RULES["preferences"]})
    await revise(memory, "存档预算是多少，帮我补全并保存", require_budget=True, preview_save=True)
    m = continued(memory, "这是给弟弟选的，3000元")
    res = await revise(m, m.shop.question, budget_yuan=3000)
    assert res.reason == "clarify" and not m.card and not m.shop.context.pending_plan
    m.get_owner.assert_not_awaited()
