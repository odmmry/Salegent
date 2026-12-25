"""不访问网络。验证检索降级和对话选证边界，模型行为通过工具调用重放。"""
from unittest.mock import AsyncMock
import json

from openai.types.chat import ChatCompletionMessage
import pytest

from app.rag import retrieval
from app.rag.consult import Consultation, GuideRequest, versions
from app.runtime.orchestration import run_agent_turn
from app.tools.catalog import Shopping
from app.tools.orders import OrderTools

QUERY = "Inventor 2026 安装要多少硬盘空间？"
REQUEST = dict(product="Inventor", release="2026", query="安装 硬盘 空间")


def test_guides_and_labels():
    queries = json.loads((retrieval.ROOT / "samples/software-guides-v1/queries.json").read_text())
    engines = json.loads((retrieval.ROOT / "samples/software-guides-v1/engine_cases.json").read_text())
    assert set(retrieval.DOCS) == {key for _,key in queries} | {key for _,_,keys in engines for key in keys}
    assert len(retrieval.DOCS) == sum(len(g["sections"]) for g in retrieval.GUIDES)
    assert versions("Inventor2026 2000个零件") == {"2026"}
    assert versions("MATLAB R2026a") == {"r2026a"}
    assert versions("Revit 2026.5") == {"2026.5"}


@pytest.fixture
def sparse(monkeypatch):
    monkeypatch.setattr(retrieval, "encoder", lambda: None)


def test_no_model_and_unsupported_release(sparse):
    rows = retrieval.rankings("安装 硬盘 空间", "Inventor", "2026")
    assert rows["bm25"] == rows["hybrid"] and rows["hybrid"][0] == "inv_storage"
    assert not rows["dense"]
    assert not retrieval.rankings("安装", "Inventor", "2024")["hybrid"]


def test_embedding_failure_keeps_keyword_results(monkeypatch):
    class Broken:
        def rank(self, query, candidates):
            raise RuntimeError("mock")
    monkeypatch.setattr(retrieval, "encoder", Broken)
    assert retrieval.rankings("显存", "Inventor", "2026")["hybrid"][0] == "inv_gpu"


@pytest.mark.anyio
@pytest.mark.parametrize("text", ["Inventor 硬盘空间", "Revit 2026", "Inventor 2024", "Inventor 2026.5"])
async def test_reject_substitution(text, sparse):
    consult = Consultation(text, [])
    assert (await consult.search(GuideRequest(**REQUEST))).reason == "clarify"
    assert not consult.offered


def call(name, **args):
    return ChatCompletionMessage(role="assistant", tool_calls=[
        dict(id="id", type="function", function=dict(name=name, arguments=json.dumps(args)))])


async def dialogue(*messages):
    complete = AsyncMock(side_effect=[call("search_guide", **REQUEST), *messages])
    data = await run_agent_turn(QUERY, OrderTools(None), complete, shopping=Shopping(None, False, None, []))
    assert [t["function"]["name"] for t in complete.call_args_list[1].args[1]] == ["cite_guide"]
    return data


@pytest.mark.anyio
async def test_repair_and_select(sparse):
    draft = ChatCompletionMessage(role="assistant", content="杜撰 999GB")
    data = await dialogue(draft, call("cite_guide", ids=["inv_storage","inv_storage"]))
    assert data["model_calls"] == 3
    assert len(data["evidence"]) == 1 and data["evidence"][0]["id"] == "inv_storage"
    assert data["answer"] == retrieval.DOCS["inv_storage"]["text"]
    blocked = await dialogue(draft, draft)
    assert blocked["stop_reason"] == "clarify" and "999GB" not in blocked["answer"]


@pytest.mark.anyio
@pytest.mark.parametrize("choice", [["sw_gpu"], ["inv_storage","fake"], ["https://example.org"]])
async def test_never_cite_non_candidate(choice, sparse):
    clarification = ChatCompletionMessage(role="assistant", content="还没核实安装空间，能提供安装说明吗？")
    data = await dialogue(call("cite_guide", ids=choice), clarification)
    assert data["answer"] == clarification.content and data["model_calls"] == 3
    assert data["stop_reason"] == "clarify"
    assert not data.get("evidence") and not data["products"]


@pytest.mark.anyio
async def test_cannot_jump_from_search_to_purchase(sparse):
    data = await dialogue(call("prepare_purchase", position=1))
    assert data["stop_reason"] == "invalid_call" and data["action"] is None


def test_only_the_evidence_selection_is_compulsory():
    from app.model.client import tool_options
    guide = Consultation(QUERY, []).tool()
    tools = [guide.schema("search_guide")]
    assert tool_options("deepseek-flash", []) == {}
    assert tool_options("deepseek-flash", tools) == {"tools": tools}
    cite = [guide.followup["cite_guide"].schema("cite_guide")]
    assert tool_options("deepseek-flash", cite)["tool_choice"] == "required"
    assert "extra_body" not in tool_options("other", cite)


@pytest.mark.parametrize("first,reply,product,release,topic,platform", [
    ("Inventor 安装空间要求？", "2026", "inventor", "2026", "storage", None),
    ("Inventor 2025 占多少空间，硬盘要求是什么", "换成 2026 呢？", "inventor", "2026", "storage", None),
    ("MATLAB 需要安装哪种 Java？", "R2026a", "matlab", "r2026a", "java", None),
    ("UE 5.6 能用 Nanite 吗？", "Mac", "unreal engine", "5.6", "nanite", "mac"),
    ("UE 5.6 Mac 上的 Lumen 要求", "Windows 呢？", "unreal engine", "5.6", "lumen", "windows"),
    ("Unity 用 Linux，Vulkan 要什么版本？", "6000.0", "unity", "6.0", "vulkan", "linux"),
])
def test_scoped_clarification_survives_without_chat_text(first, reply, product, release, topic, platform):
    memory = Consultation(first, [], previous={}).scope
    next_turn = Consultation(reply, [], previous=memory)
    assert next_turn.scope["product"] == product and next_turn.scope["releases"] == [release]
    assert next_turn.scope["platforms"] == ([platform] if platform else [])
    assert topic in next_turn.focus.required and next_turn.needs_source()


@pytest.mark.parametrize("other", ["2026 元", "2026年下单", "2026-01-01", "2026个零件", "我的预算是2026", "VS 2026"])
def test_unrelated_year_never_sets_release(other):
    initial = Consultation("Inventor 需要多少显存？", [], previous={})
    current = Consultation(other, [], previous=initial.scope)
    assert not current.scope["releases"]


def test_switch_software_or_cancel_version_forgets_prior_scope():
    old = Consultation("Inventor 2026 显存要求", [], previous={}).scope
    new = Consultation("Revit 呢？", [], previous=old)
    assert new.scope == dict(product="revit", releases=[], platforms=[], topics=[], open_question=False)
    assert not Consultation("我忘了版本", [], previous=old).scope["releases"]
    assert not Consultation("比较 Inventor 和 Revit", [], previous=old).scope


@pytest.mark.anyio
async def test_followup_cannot_silently_replace_version_or_product():
    memory = Consultation("Inventor 安装要多少硬盘空间", [], previous={}).scope
    turn = Consultation("2026", [], previous=memory)
    wrong = await turn.search(GuideRequest(product="Inventor", release="2025", query="安装"))
    assert wrong.code == "release_mismatch" and not turn.offered
    await turn.search(GuideRequest(product="Inventor", release=None, query="显存"))
    assert "inv_storage" in turn.offered
    from app.rag.consult import Citation
    invalid = await turn.select(Citation(ids=["sw_gpu"]))
    assert invalid.code == "invalid_citation" and not turn.cited


@pytest.mark.parametrize("correction", [
    "说错了，是 2026 版。", "我看了下，我们用的是2026版", "版本其实是 2026",
    "换到 2026 呢", "不对，2026", "2026，刚刚看错了",
])
def test_explicit_correction_overrides_wrong_software_year(correction):
    old = Consultation("Inventor 2024 对显存有什么建议？", [], previous={}).scope
    turn = Consultation(correction, [], previous=old)
    assert turn.scope["releases"] == ["2026"]
    assert "vram" in turn.focus.required and turn.needs_source()


@pytest.mark.parametrize("question", [
    "Inventor 是2026年买的，对显存有要求吗？", "Inventor 安装日期 2026-01-02",
    "Inventor，预算2026，能装吗？", "Inventor 用 VS 2026 版吗？",
])
def test_dates_and_other_versions_in_product_question(question):
    assert not Consultation(question, [], previous={}).scope["releases"]


@pytest.mark.anyio
async def test_ambiguous_follow_up_does_not_keep_stale_version():
    old = Consultation("Inventor 2024 对显存有什么建议？", [], previous={}).scope
    turn = Consultation("可能是 2025 版或 2026 版", [], previous=old)
    assert turn.scope["releases"] == ["2025", "2026"]
    for release in ("2024", "2025", "2026"):
        reply = await turn.search(GuideRequest(product="Inventor", release=release, query="显存"))
        assert reply.code == "release_mismatch"
