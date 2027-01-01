from copy import deepcopy

import pytest
from app.tools.alternatives import Compare, Decide, install

from tests.tools import test_open_planning as base

memory = base.memory
pytestmark = pytest.mark.anyio


def prepare(memory):
    s = memory.shop
    s.context.clear_selection_artifacts()
    s.context.category = None
    s.recent = []
    s.question = (
        "笔记本，我比较便宜款和内存最大款，同内存要便宜的，多花不超过100元我就买内存大的，否则最低价"
    )
    tools = {}
    install(s, tools)
    return tools["probe_rankings"]


@pytest.mark.parametrize("choice,expected", [(1, "m0"), (2, "m1"), (0, None), (3, None)])
async def test_model_chooses_after_reads(memory, choice, expected):
    tool = prepare(memory)
    s = memory.shop
    before = deepcopy(s.context)
    report = await tool.execute(
        Compare(
            category="laptop",
            options=[
                {"field": "price", "direction": "min"},
                {"field": "ram_gb", "direction": "max", "cheaper_on_tie": True},
            ],
        )
    )
    assert isinstance(report, dict) and [r["price"] for r in report["options"]] == [3999, 4099]
    assert s.context == before and not s.cards
    result = await tool.followup["choose_ranking"].execute(
        Decide(choice=choice, condition="多花不超过100元")
    )
    if expected:
        assert s.context.recent == [expected] and "差价 100 元" in result.answer
    else:
        assert result.reason == "clarify" and s.context == before
    memory.get_owner.assert_not_awaited()


async def test_exclude_pending_or_saved_requests(memory):
    prepare(memory)
    s = memory.shop
    for q in ["上次的方案如果不贵就行", "先保存，否则不看"]:
        s.question = q
        tools = {}
        assert not install(s, tools) and not tools
