"""覆盖分组召回、按缺口补查和证据隔离。模型输出可控，使用临时知识库。"""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from app.rag import guide_groups as gg, retrieval
from app.knowledge import client
from app.knowledge.search import retrieve
from app.runtime.orchestration import run_agent_turn
from app.tools.catalog import Shopping
from app.tools.orders import OrderTools
from tests.runtime.test_feedback import call, say

pytestmark = pytest.mark.anyio
Q = "Inventor 2026 的安装空间、运行内存和学校素材包大小？"


@pytest.fixture(autouse=True)
def sparse(monkeypatch):
    monkeypatch.setattr(retrieval, "encoder", lambda: None)


def plan(*queries, **kwargs):
    return gg.Plan(product="Inventor", release="2026", parts=[gg.Need(quote=q,query=q) for q in queries], **kwargs)


def choices(*values):
    return gg.Selection(items=[gg.Choice(part=i, ids=ids, retry=retry) for i, ids, retry in values])


def cite(*values):
    return call("cite_guide", **choices(*values).model_dump())


async def run(p, *answers):
    model = AsyncMock(side_effect=[call("search_guide", **p.model_dump()), *answers])
    result = await run_agent_turn(Q, OrderTools(None), model, shopping=Shopping(None, False, None, []))
    return result, model


async def test_only_missing_need_retried_and_evidence_merged(monkeypatch):
    search = AsyncMock(wraps=client.search)
    monkeypatch.setattr(client, "search", search)
    result, model = await run(plan("安装空间","zzqqvv"),
                              cite((1,["inv_storage"],None),(2,[],"内存")),
                              cite((2,["inv_memory"],None)))
    requests = [c.args[0] for c in search.await_args_list]
    assert [r.query for r in requests] == ["安装空间","zzqqvv","内存"]
    assert requests[2].revision and requests[2].revision == retrieve(requests[0]).revision
    assert [e["id"] for e in result["evidence"]] == ["inv_storage","inv_memory"]
    assert result["stop_reason"] == "answered" and result["model_calls"] == 3
    messages, tools = model.await_args_list[-1].args
    assert [t["function"]["name"] for t in tools] == ["cite_guide"]
    data = json.loads(messages[-1]["content"])["data"]
    assert [item["part"] for item in data["tasks"]] == [2] and data["retries_left"] == 0


async def test_partial_keeps_known_answer_and_mentions_user_gap():
    result, model = await run(plan("安装空间","学校素材包大小"),
                              cite((1,["inv_storage"],None),(2,[],"zzzqq")))
    assert result["stop_reason"] == "partial" and model.await_count == 2
    assert "40 GB" in result["answer"] and "学校素材包大小" in result["answer"]
    assert "zzzqq" not in result["answer"]


async def test_group_cannot_borrow_id_even_if_other_group_saw_it():
    turn = gg.GroupedConsultation(Q, [])
    packet = await turn.start(plan("内存", "硬盘"))
    assert "inv_storage" not in packet["tasks"][0]["candidates"]
    assert "inv_storage" in packet["tasks"][1]["candidates"]
    final = await turn.choose(choices((1,["inv_storage"],None),(2,["inv_storage"],None)))
    assert final.reason == "partial" and [d["id"] for d in turn.cited] == ["inv_storage"]


async def test_shared_passage_belongs_to_both_and_renders_once():
    turn = gg.GroupedConsultation(Q, [])
    packet = await turn.start(plan("安装", "硬盘"))
    assert sum(r["id"] == "inv_storage" for r in packet["passages"]) == 1
    final = await turn.choose(choices((1,["inv_storage"],None),(2,["inv_storage"],None)))
    assert final.reason == "answered" and final.answer.count("40 GB") == 1


async def test_completed_group_cannot_be_overwritten_after_retry():
    turn = gg.GroupedConsultation(Q, [])
    await turn.start(plan("安装空间", "zzqq"))
    await turn.choose(choices((1,["inv_storage"],None),(2,[],"内存")))
    final = await turn.choose(choices((1,["inv_memory"],None)))
    assert final.reason == "partial" and [d["id"] for d in turn.cited] == ["inv_storage"]


async def test_retry_limit_and_rejected_passages_scrubbed():
    result, model = await run(plan("内存"), cite((1,[],"硬盘")), cite((1,[],"其他")),
                              say("暂时无法核实，请提供课程资料。"))
    assert result["stop_reason"] == "clarify" and not result.get("evidence")
    assert model.await_count == 4
    messages = model.call_args.args[0]
    observations = [json.loads(m["content"])["data"] for m in messages if m["role"] == "tool"]
    assert observations and all(o["passage_count"] == 0 and o["passages"] == [] for o in observations)
    assert all(o == {"cited": 0, "passage_count": 0, "passages": []} for o in observations[:-1])


async def test_parallelism_dedup_and_total_reads(monkeypatch):
    active = peak = 0
    async def read(req):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(.01)
        active -= 1
        return retrieve(req)
    monkeypatch.setattr(client, "search", read)
    turn = gg.GroupedConsultation(Q, [])
    await turn.start(plan("内存", "内存", "硬盘", "显存", "显卡", "主频"))
    assert peak == gg.MAX_PARALLEL and turn.reads == 5
    await turn.choose(choices(*[(i, [], f"表格{i}") for i in range(1,7)]))
    assert turn.reads == gg.MAX_READS and turn.pending == [1]


async def test_same_query_cannot_trigger_retry():
    turn = gg.GroupedConsultation(Q, [])
    await turn.start(plan("CPU"))
    final = await turn.choose(choices((1,[],"cpu")))
    assert final.code == "no_reference" and turn.reads == 1


@pytest.mark.parametrize("problem", ["timeout", "revision"])
async def test_one_lookup_fails_others_survive(monkeypatch, problem):
    async def read(req):
        if req.query == "内存":
            if problem == "timeout":
                raise client.KnowledgeUnavailable("timeout")
            return retrieve(req).model_copy(update={"revision":"0"*64})
        return retrieve(req)
    monkeypatch.setattr(client,"search",read)
    turn = gg.GroupedConsultation(Q, [])
    packet = await turn.start(plan("硬盘", "内存"))
    assert [r["part"] for r in packet["tasks"]] == [1]
    final = await turn.choose(choices((1,["inv_storage"],None)))
    assert final.reason == "partial" and "40 GB" in final.answer and "内存" in final.answer
    assert "稍后重试" in final.answer and "请补充" not in final.answer


async def test_context_budget_cannot_publish_hidden_candidates(monkeypatch):
    monkeypatch.setattr(gg, "PASSAGE_BUDGET", 2)
    turn = gg.GroupedConsultation(Q, [])
    packet = await turn.start(plan("安装空间"))
    assert not packet["passages"] and not turn.offered
    assert (await turn.choose(choices((1,["inv_storage"],None)))).code == "invalid_citation"


async def test_explicit_overflow_and_no_fabricated_quote():
    p = plan("硬盘", "zzqq", more=True)
    p.parts[1].quote = "承诺999GB"
    result, _ = await run(p, cite((1,["inv_storage"],None),(2,[],None)))
    assert result["stop_reason"] == "partial" and "未核对" in result["answer"]
    assert "999GB" not in result["answer"] and "zzqq" not in result["answer"]


async def test_multi_request_preserves_known_scope_and_cannot_switch_version():
    turn = gg.GroupedConsultation("内存和硬盘呢？", [], previous=gg.GroupedConsultation(Q, [], previous={}).scope)
    p = plan("内存", "硬盘")
    p.release = "2025"
    assert (await turn.start(p)).code == "release_mismatch"
    p.release = None
    packet = await turn.start(p)
    assert packet["release"] == "2026" and len(packet["tasks"]) == 2


async def test_context_only_does_not_add_a_gap_or_a_citation():
    turn = gg.GroupedConsultation(Q, [])
    await turn.start(plan("内存", "硬盘"))
    outcome = await turn.choose(gg.Selection(items=[
        gg.Choice(part=1, ids=["inv_memory"], match="context"),
        gg.Choice(part=2, ids=["inv_storage"])]))
    assert outcome.reason == "answered" and [d["id"] for d in turn.cited] == ["inv_storage"]


async def test_missing_or_duplicate_item_does_not_remove_another_groups_answer():
    for tail in ([], [gg.Choice(part=2,ids=["inv_memory"])] * 2):
        turn = gg.GroupedConsultation(Q, [])
        await turn.start(plan("硬盘", "内存"))
        result = await turn.choose(gg.Selection(items=[gg.Choice(part=1,ids=["inv_storage"]), *tail]))
        assert result.reason == "partial" and "内存" in result.answer
        assert [d["id"] for d in turn.cited] == ["inv_storage"]


async def test_model_timeout_during_retry_keeps_previous_verified_facts():
    result, _ = await run(plan("硬盘", "zzqq"),
                          cite((1,["inv_storage"],None),(2,[],"内存")), TimeoutError())
    assert result["stop_reason"] == "partial" and "40 GB" in result["answer"]
    assert [e["id"] for e in result["evidence"]] == ["inv_storage"]


async def test_missing_match_overrides_accidentally_attached_reference():
    turn = gg.GroupedConsultation(Q, [])
    await turn.start(plan("硬盘", "安装"))
    final = await turn.choose(gg.Selection(items=[
        gg.Choice(part=1,ids=["inv_storage"]),
        gg.Choice(part=2,match="missing",ids=["inv_storage"])]))
    assert final.reason == "partial" and "暂时无法核实" in final.answer


async def test_legacy_flat_selection_cannot_cover_other_parts():
    turn = gg.GroupedConsultation(Q, [])
    await turn.start(plan("硬盘", "内存"))
    result = await turn.choose(gg.Selection.model_validate(dict(ids=["inv_storage"])))
    assert result.reason == "partial" and "内存" in result.answer
    assert (await turn.choose(choices((2,["inv_memory"],None)))).code == "invalid_citation"


async def test_restores_only_omitted_fragments_from_the_user_and_keeps_numbers_stable():
    turn = gg.GroupedConsultation(Q, [])
    await turn.start(plan("安装空间"))
    pick = choices((1, ["inv_storage"], None))
    pick.omitted = ["模型编造的需求", "运行内存", "运行内存", "学校素材包大小"]
    second = await turn.choose(pick)
    assert turn.omissions == 2 and turn.reads == 3
    assert [g.label for g in turn.groups.values()] == ["安装空间","运行内存","学校素材包大小"]
    assert second["retries_left"] == 0 and turn.pending == [2]
    assert not turn.groups[3].candidates
    final = await turn.choose(choices((2, ["inv_memory"], None)))
    assert final.reason == "partial" and "学校素材包大小" in final.answer
    assert [x["id"] for x in turn.cited] == ["inv_storage", "inv_memory"]


async def test_stage_prompt_is_scoped_to_selection_and_reset_before_clarification():
    result, model = await run(plan("硬盘"), cite((1, [], None)),say("暂时无法确认，请提供具体资料。"))
    prompts = [entry.args[0][0]["content"] for entry in model.await_args_list]
    assert prompts[0] == prompts[2] and prompts[1] == gg.EVIDENCE_PROMPT
    assert result["stop_reason"] == "clarify"


async def test_omitted_uses_same_global_budget():
    turn = gg.GroupedConsultation(Q, [])
    await turn.start(plan("安装空间","内存","显卡","显存","系统","核心数"))
    selection = choices((1,["inv_storage"],None), *[(i,[],None) for i in range(2,7)])
    selection.omitted = ["学校素材包大小"]
    final = await turn.choose(selection)
    assert turn.reads == gg.MAX_READS and turn.more and final.reason == "partial"


# 将本次 Codex 审阅的拆分方案固化为输入，重跑真实检索与选证校验，不测试模型自己能否拆对。
@pytest.mark.parametrize("question,product,release,parts,gap", [
    ("Inventor 2026 安装要腾多大地方，还得预留多少空间给我学校发的素材包？",
     "Inventor", "2026", [("安装", "安装空间", "inv_storage")], "学校发的素材包"),
    ("Revit 2026 的 Windows 入门内存和 Enscape 插件最低显存能一起告诉我吗？",
     "Revit", "2026", [("入门内存", "入门内存", "rvt_ram")], "Enscape 插件最低显存"),
    ("Inventor 2026 显存门槛和安装空间都说一下，还要告诉我私有插件 XKit 的兼容性。",
     "Inventor", "2026", [("显存门槛", "显存", "inv_gpu"), ("安装空间", "安装空间", "inv_storage")], "私有插件 XKit"),
    ("Unity 6.0 在 Mac 上还需要 Rosetta 吗、光照烘焙能用 CPU 吗、我做的场景会稳定 120 帧吗？",
     "Unity", "6.0", [("Rosetta", "Rosetta", "unity_mac_os"), ("光照烘焙", "光照烘焙", "unity_mac_bake")], "稳定 120 帧"),
    ("Mac 开发 UE 5.6，Xcode 和 macOS 分别要多新？最低内存呢？能保证我的项目十秒加载完吗？",
     "Unreal Engine", "5.6", [("Xcode", "Xcode", "ue_mac_ide"), ("macOS", "macOS", "ue_mac_os"),
                              ("最低内存", "最低内存", "ue_mac_ram")], "十秒加载完"),
])
async def test_partial_plans_locally(question, product, release, parts, gap):
    needs = [gg.Need(quote=q, query=s) for q,s,_ in parts] + [gg.Need(quote=gap, query=gap)]
    plan_call = call("search_guide", product=product, release=release, parts=[p.model_dump() for p in needs])
    refs = [(i,[key],None) for i,(_,_,key) in enumerate(parts,1)]
    model = AsyncMock(side_effect=[plan_call, cite(*refs, (len(needs),[],None))])
    result = await run_agent_turn(question, OrderTools(None), model, shopping=Shopping(None, False, None, []))
    assert result["stop_reason"] == "partial" and gap in result["answer"]
    assert [e["id"] for e in result["evidence"]] == [key for _,_,key in parts]


async def test_explicit_zero_and_independent_counts_after_retry():
    turn = gg.GroupedConsultation(Q, [])
    first = await turn.start(plan("安装空间", "zzqqvv"))
    assert first["passage_count"] == len(first["passages"]) > 0
    assert first["tasks"][1]["candidate_count"] == 0
    assert first["tasks"][1]["candidates"] == []
    second = await turn.choose(choices((1, ["inv_storage"], None), (2, [], "内存")))
    assert second["tasks"][0]["candidate_count"] == len(second["tasks"][0]["candidates"]) > 0
    assert first["tasks"][1]["candidates"] == []


async def test_zero_is_visible_in_model_request():
    result, model = await run(plan("zzqqvv"), cite((1, [], None)), say("尚无可用资料。"))
    messages, _ = model.await_args_list[1].args
    data = json.loads(messages[-1]["content"])["data"]
    assert (data["passage_count"], data["passages"]) == (0, [])
    assert data["tasks"][0]["candidate_count"] == 0
    assert messages[0]["content"].startswith(gg.AUDIT_ROLE)
    assert "evidence" not in result or not result["evidence"]


async def test_retry_reusing_prior_passage_does_not_conflate_new_and_available():
    turn = gg.GroupedConsultation(Q, [])
    first = await turn.start(plan("安装空间", "zzqqvv"))
    assert "inv_storage" in first["tasks"][0]["candidates"]
    packet = await turn.choose(choices((1, ["inv_storage"], None), (2, [], "安装空间")))
    assert (packet["passage_count"], packet["passages"]) == (0, [])
    task, = packet["tasks"]
    assert task["candidate_count"] == len(task["candidates"]) > 0
    assert "inv_storage" in task["candidates"]
