"""主题提示只影响候选排序。引用阶段校验来源和范围，选证质量由独立评测衡量。"""
import json
from unittest.mock import AsyncMock
from itertools import permutations

import pytest
from app.rag import retrieval
from app.rag.guide_policy import Focus, TOPICS
from app.rag.consult import Consultation, Citation, GuideRequest
from app.runtime.orchestration import run_agent_turn
from app.tools.catalog import Shopping
from app.tools.orders import OrderTools
from tests.runtime.test_feedback import call, say

Q = "Inventor 2026 的处理器核数和硬盘空间要求是什么？"
REQUEST = dict(product="Inventor", release="2026", query="2026 处理器 硬盘 安装包 内存")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(retrieval,"encoder",lambda:None)


def test_order_stable_and_never_expands_scope():
    focus = Focus.from_question(Q)
    for order in permutations(["inv_storage","inv_sheet","inv_memory","inv_cpu"]):
        result = focus.rerank(order)
        assert result[:2] == [key for key in order if key in ("inv_storage","inv_cpu")]
        assert result[-1] == next(key for key in order if key in ("inv_sheet","inv_memory"))
    assert focus.rerank(["inv_sheet"]) == ["inv_sheet"]
    assert focus.rerank([]) == []
    assert Focus.from_question("配置如何").rerank(["inv_cpu","inv_memory"])==["inv_cpu","inv_memory"]
    assert set(TOPICS)==set(retrieval.DOCS)



# 保留历史实验的校验策略以供对照。线上不得调用这两项规则。
@pytest.mark.parametrize("text,accepted,rejected",[
    ("显卡内存要多大",["inv_gpu"],["inv_memory"]),
    ("运行内存和显存要求",["inv_memory","inv_gpu"],["inv_gpu"]),
    ("虚拟机分配多少内存",["rvt_mac"],["rvt_ram"]),
    ("Windows 入门内存",["rvt_ram"],["rvt_mac"]),
    ("虚拟机要配 GPU 吗",["sw_vm"],["sw_gpu"]),
    ("ＣＰＵ 主频",["inv_cpu"],["inv_memory"]),
    ("Java 依赖",["mat_java"],["mat_chip"]),
    ("只问表格不要讲别的",["inv_sheet"],["inv_sheet","inv_platform"]),
])
def test_historical_topic_validation(text,accepted,rejected):
    focus=Focus.from_question(text)
    assert not focus.validate(accepted)
    assert focus.validate(rejected)


@pytest.mark.anyio
@pytest.mark.parametrize("question,product,release,ids", [
    ("M1 Mac 用 Unity 2022.3 出光照贴图，处理器可以替显卡干这个吗？", "Unity", "2022.3",
     ["unity22_mac_bake"]),
    ("SOLIDWORKS 2026，游戏卡能否通过认证看哪儿？整机买 16G 还是 32G？", "SOLIDWORKS", "2026",
     ["sw_gpu", "sw_memory"]),
    ("给 UE 5.6 配 Mac，芯片门槛和推荐内存能一起看吗？", "UE", "5.6",
     ["ue_mac_chip", "ue_mac_ram"]),
])
async def test_model_selects_without_topic_veto(monkeypatch, question, product, release, ids):
    def forbidden(*args, **kwargs):
        pytest.fail("选证后不得按主题重判或删减引用")
    monkeypatch.setattr(Focus, "trim", forbidden)
    monkeypatch.setattr(Focus, "validate", forbidden)
    model = AsyncMock(side_effect=[call("search_guide", product=product, release=release, query=question),
                                   call("cite_guide", ids=ids)])
    row = await run_agent_turn(question, OrderTools(None), model, shopping=Shopping(None, False, None, []))
    assert [e["id"] for e in row["evidence"]] == ids
    assert [e["text"] for e in row["evidence"]] == [retrieval.DOCS[k]["text"] for k in ids]
    assert row["model_calls"] == 2 and row["tools"] == ["search_guide", "cite_guide"]
    messages, tools = model.call_args.args
    assert [tool["function"]["name"] for tool in tools] == ["cite_guide"]
    assert "requested_topics" not in str(messages) and question in str(messages)


@pytest.mark.anyio
async def test_empty_selection_clears_passages_before_clarification():
    model = AsyncMock(side_effect=[call("search_guide", **REQUEST), call("cite_guide", ids=[]),
                                   say("还无法核实完整配置。")])
    row = await run_agent_turn(Q, OrderTools(None), model, shopping=Shopping(None, False, None, []))
    assert not row.get("evidence") and row["stop_reason"] == "clarify" and model.await_count == 3
    messages = model.call_args.args[0]
    observations = [json.loads(m["content"])["data"] for m in messages if m["role"] == "tool"]
    assert observations and all(o["passage_count"] == 0 and o["passages"] == [] for o in observations)
    assert all(o == {"cited": 0, "passage_count": 0, "passages": []} for o in observations[:-1])


@pytest.mark.anyio
async def test_new_search_invalidates_previous_candidates_even_on_error():
    consult = Consultation("Inventor 2026 最低运行内存要求", [])
    await consult.search(GuideRequest(**REQUEST))
    await consult.select(Citation(ids=["inv_memory"]))
    assert consult.cited
    await consult.search(GuideRequest(**dict(REQUEST, release="2023")))
    assert not consult.offered and not consult.cited
    assert (await consult.select(Citation(ids=["inv_memory"]))).code == "invalid_citation"


@pytest.mark.anyio
async def test_foreign_id_rejects_entire_selection():
    consult = Consultation(Q, [])
    await consult.search(GuideRequest(**REQUEST))
    assert "inv_storage" in consult.offered
    answer = await consult.select(Citation(ids=["inv_storage", "sw_gpu"]))
    assert answer.code == "invalid_citation" and not consult.cited


@pytest.mark.parametrize("question,choices,kept", [
    ("Revit 2026 苹果虚拟机分配多少内存？", ["rvt_ram", "rvt_mac"], ["rvt_mac"]),
    ("Revit 2026 系统位数有要求吗？苹果有原生客户端吗？", ["rvt_os", "rvt_mac"], ["rvt_os", "rvt_mac"]),
    ("SOLIDWORKS 2026 多大内存，Mac 上能直接建模吗？", ["sw_memory", "sw_platform"], ["sw_memory", "sw_platform"]),
    ("Inventor 2026 要多大内存，SSD 剩多少才行？", ["inv_memory", "inv_storage"], ["inv_memory", "inv_storage"]),
    ("SOLIDWORKS 2026 在 Windows 10 能直接装吗？", ["sw_windows", "sw_platform"], ["sw_windows"]),
])
def test_historical_reference_trimming(question, choices, kept):
    focus = Focus.from_question(question)
    assert focus.trim(choices) == kept
    assert focus.validate(kept) is None


@pytest.mark.anyio
async def test_direct_claim_must_be_checked_before_display():
    model = AsyncMock(side_effect=[say("最低要求 99 核。"), call("search_guide", **REQUEST),
                                   call("cite_guide", ids=["inv_storage", "inv_cpu"])])
    result = await run_agent_turn(Q, OrderTools(None), model, shopping=Shopping(None, False, None, []))
    assert result["tools"] == ["search_guide", "cite_guide"]
    assert "99 核" not in str(result)
    assert model.await_count == 3


@pytest.mark.anyio
async def test_repeated_reference_is_rendered_once():
    consult = Consultation(Q, [])
    await consult.search(GuideRequest(**REQUEST))
    result = await consult.select(Citation(ids=["inv_storage", "inv_storage"]))
    assert [e["id"] for e in consult.cited] == ["inv_storage"]
    assert result.answer == retrieval.DOCS["inv_storage"]["text"]


@pytest.mark.anyio
@pytest.mark.parametrize("other", ["cite_guide", "search_guide"])
async def test_malformed_selection_cannot_restart_search_or_publish_multiple_calls(other):
    bad = call("cite_guide", ids=["inv_storage"])
    bad.tool_calls.extend(call(other, ids=["never_replay"]).tool_calls)
    model = AsyncMock(side_effect=[call("search_guide", **REQUEST), bad,
                                   call("cite_guide", ids=["inv_cpu", "inv_storage"])])
    row = await run_agent_turn(Q, OrderTools(None), model, shopping=Shopping(None, False, None, []))
    assert row["tools"] == ["search_guide", "cite_guide"]
    assert [e["id"] for e in row["evidence"]] == ["inv_cpu", "inv_storage"]
    messages, tools = model.call_args.args
    assert "never_replay" not in str(messages)
    assert [tool["function"]["name"] for tool in tools] == ["cite_guide"]


@pytest.mark.anyio
async def test_repeated_out_of_scope_actions_end_safely():
    invalid = call("search_guide", **REQUEST)
    model = AsyncMock(side_effect=[invalid, invalid, invalid])
    row = await run_agent_turn(Q, OrderTools(None), model, shopping=Shopping(None, False, None, []))
    assert row["tools"] == ["search_guide"] and model.await_count == 3
    assert row["stop_reason"] == "clarify" and not row.get("evidence")
