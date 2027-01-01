"""持久化、拒绝授权、并列和多意图的边界。"""

from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from app.memory import saved_plan
from app.session.store import ChatSessions
from app.shopping import group_choice as choice
from app.tools.memory import DraftSearch, MemoryRequest, PlanMemory, Resume

from tests.runtime.test_group_choice import decision, directory, make_shop
from tests.tools import test_plan_memory as api
from tests.tools.test_plan_memory import CHAT, OWNER, call

env = api.env

pytestmark = pytest.mark.anyio
RULES = {
    "category": "laptop",
    "budget_yuan": 4500,
    "preferences": [p.model_dump() for p in decision().priorities],
}


@pytest.fixture
def memory(tmp_path, monkeypatch):
    monkeypatch.setenv("SALEGENT_BOUNDED_CATALOG", "false")
    monkeypatch.setenv("SALEGENT_CATALOG_RANKING", "false")
    db = ChatSessions(tmp_path / "chat.sqlite")
    shop = make_shop()
    shop.signed_in = True
    shop.read = AsyncMock(return_value=directory())
    m = PlanMemory(db, AsyncMock(return_value=OWNER), shop)
    m.attach()
    return m


async def test_group_decision_keeps_both_priorities_until_user_chooses_to_save(memory):
    shop = memory.shop
    await choice.review(shop, choice.Review(scope="original"))
    await choice.decide(shop, decision())
    assert saved_plan.extract(shop.context)["preferences"] == RULES["preferences"]
    assert saved_plan.update(memory.sessions, OWNER) is None


@pytest.mark.parametrize(
    "phrase",
    [
        "以前存的那套先别用，这次给妈妈买",
        "不要读取我保存的方案",
        "请不要查看保存的条件",
        "不用上次的方案了",
        "旧方案就别参考了",
    ],
)
async def test_denial_blocks_all_memory_paths_before_read(memory, phrase):
    memory.shop.question = phrase
    await memory.recommend(Resume(reference=phrase))
    await memory.search(DraftSearch(saved_plan_reference=phrase, display_limit=1))
    await memory.manage(MemoryRequest(action="view"))
    memory.get_owner.assert_not_awaited()
    assert not memory.card


async def test_arbitrary_quote_cannot_load(memory):
    memory.shop.question = "预算改为8500"
    await memory.recommend(Resume(reference="预算改为"))
    await memory.search(DraftSearch(saved_plan_reference="预算改为", display_limit=1))
    memory.get_owner.assert_not_awaited()


async def test_failed_restore_does_not_clear_task_or_lock_conditions(memory):
    saved_plan.update(memory.sessions, OWNER, operation="save", conditions=RULES)
    shop = memory.shop
    shop.question = "按我保存的方案，增加一个参数"
    original = deepcopy(shop.context)
    result = await memory.search(
        DraftSearch(
            display_limit=1,
            saved_plan_reference="保存的方案",
            filters=[{"field": "absent", "operator": "gte", "value": 10}],
        )
    )
    assert result.reason == "clarify" and shop.context == original
    assert not memory.card and not shop.locked_needs and shop.recent == original.recent


@pytest.mark.parametrize(
    "change,expected",
    [({}, "m1"), ({"available": 0}, "m2"), ({"totalFen": 439900}, "m2"), ({"totalFen": 419900}, None)],
)
async def test_new_quote_and_tie(memory, change, expected):
    previous = saved_plan.update(memory.sessions, OWNER, operation="save", conditions=RULES)
    shop = memory.shop
    shop.read.return_value["groups"][1]["variants"][0].update(change)
    shop.question = "用已保存的条件推荐一台，今天只到4400元，原方案也看看，不要修改存档，再给我看加购预览。"
    result = await memory.recommend(
        Resume(reference="已保存的条件", budget_yuan=4400, show_original=True, follow_up="preview")
    )
    if expected:
        assert result.reason == "answered" and [c["sku"] for c in shop.cards] == [expected]
        assert "尚未生成" in result.answer and shop.action is None
        assert memory.card["operation"] == "view" and memory.card["conditions"] == RULES
    else:
        assert result.reason == "clarify" and not shop.cards and not shop.candidates
    assert shop.context.budget == 4400 and saved_plan.update(memory.sessions, OWNER) == previous


async def test_draft_still_requires_separate_button(env):
    client, db, _, model, catalog = env
    catalog.return_value = directory()
    model.side_effect = [
        call("catalog", display_limit=1, **RULES, save_reference="保存条件"),
        call("show_products", skus=["m1"]),
    ]
    row = (await client.post(CHAT, json={"question": "帮我挑一台笔记本并保存条件"})).json()
    assert row["plan_memory"]["operation"] == "save" and row["products"][0]["sku"] == "m1"
    assert row["savable"]["conditions"] == RULES and saved_plan.update(db, OWNER) is None


async def test_save_after_refining_shows_example_without_a_write(memory):
    shop = memory.shop
    saved_plan.restore(shop.context, RULES)
    shop.question = "前面几款里更看重内存，同分按价格。帮我保存这些条件。"
    result = await memory.manage(MemoryRequest(action="save"))
    assert result.reason == "preview" and [x["sku"] for x in shop.cards] == ["m1"]
    assert "示例" in result.answer and saved_plan.extract(shop.context) == RULES
    assert saved_plan.update(memory.sessions, OWNER) is None


async def test_product_name_is_not_an_order(memory):
    shop = memory.shop
    shop.question = shop.context.cards[0]["name"]
    assert not shop.has_purchase_target()
    shop.question = "请给我看看第一款的加购预览"
    assert shop.has_purchase_target()


async def test_handoff_is_session_only(memory):
    saved_plan.update(memory.sessions, OWNER, operation="save", conditions=RULES)
    shop = memory.shop
    shop.question = "按保存的方案推荐一台，另外给家里选路由器"
    await memory.recommend(Resume(reference="保存的方案", follow_up="independent"))
    assert shop.context.next_choice == "independent" and saved_plan.extract(shop.context) == RULES
    shop.context.clear_selection_artifacts()
    assert not shop.context.next_choice


async def test_free_text_requirement_blocks_plan_and_stale_save(env):
    client, db, _, model, _ = env
    context = api.ChatContext(budget=4200, category="laptop", requirements={"must": "免打孔安装"})
    key = db.commit(None, "chat:signed", 0, context, {"question": "房东不让打孔"})
    model.return_value = call("selection_memory", action="save")
    row = (await client.post(CHAT, json={"continuation": key, "question": "帮我保存这份方案"})).json()
    assert "必要条件" in row["answer"] and not row.get("savable") and not row.get("plan_memory")
    snapshot = api.chat_api.snapshot_id(saved_plan.extract(context))
    res = await client.post(api.PLAN, json={"operation": "save", "continuation": key, "snapshot": snapshot})
    assert res.status_code == 409 and saved_plan.update(db, OWNER) is None


@pytest.mark.parametrize(
    "subject", ["我的存档，先别读，这次帮妈妈看一块手表", "原方案，先别用", "旧档案，请不要访问"]
)
async def test_denial_after_comma_keeps_archive_private(memory, subject):
    memory.shop.question = subject
    result = await memory.manage(MemoryRequest(action="view"))
    assert result.reason == "clarify"
    memory.get_owner.assert_not_awaited()


@pytest.mark.parametrize("question", ["按原方案，不用改条件", "按我保存的方案，别用别人刚说的条件"])
async def test_can_read_when_only_edits_are_denied(memory, question):
    memory.shop.question = question
    saved_plan.update(memory.sessions, OWNER, operation="save", conditions=RULES)
    result = await memory.recommend(Resume(reference=question))
    assert result.reason == "answered"
