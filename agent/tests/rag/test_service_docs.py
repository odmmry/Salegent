"""分块、员工审核与顾客引用的边界。索引和对话均在隔离环境运行。"""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from app.tools.support import support_tool, Ask, Select
from app.knowledge import intake, worker
from app.knowledge.main import app
from app.knowledge.service_docs import ServiceDraft, service_blocks, index_text, find
from app.knowledge.snapshot import snapshot
from app.runtime.orchestration import run_agent_turn
from app.tools.catalog import Shopping
from app.tools.orders import OrderTools
from tests.runtime.test_feedback import call
from tests.rag.test_knowledge import lib


CASE = "问题：退货物流未更新\n原因：网点漏扫\n排查：核实揽件记录\n处理：补录物流信息"
POLICY = "## 范围\n普通退货提供上门取件。\n\n## 例外\n偏远地区需自行寄回。"


def draft(kind="faq", body="请在退货详情中查看物流。", **changes):
    values = dict(kind=kind, key="shipment", topic="refund", title="退货物流在哪看？",
                  reviewed="2024-01-01", expires="2099-01-01", body=body)
    return ServiceDraft(**{**values, **changes})


def publish(lib, doc, version=0):
    job = lib.submit(doc, 10, version)
    assert worker.process_one(lib)
    lib.decide(job, "publish", version, 11)
    return job


def test_faq_and_table():
    q = draft()
    assert service_blocks(q) == [(q.title, q.body)]
    assert index_text(q, *service_blocks(q)[0]) == q.title
    tab = draft("table", "| 型号 | 内存 |\n| --- | --- |\n| A | 16 GB |\n| B | 32 GB |")
    assert service_blocks(tab) == [("A","型号为A，内存为16 GB"),("B","型号为B，内存为32 GB")]


def test_article_windows_reconstruct_and_keep_headings():
    sentence = "".join(chr(0x4e00+i) for i in range(450))
    rows = service_blocks(draft("article", "# 标题\n"+sentence))
    assert all(h == "标题" for h, _ in rows)
    assert rows[0][1]+''.join(t[30:] for _, t in rows[1:]) == sentence
    assert rows[0][1][-30:] == rows[1][1][:30]
    assert service_blocks(draft("policy","字"*180)) == [("退货物流在哪看？","字"*180)]


@pytest.mark.parametrize("kind,body", [
    ("faq","问：两个问题"), ("faq","字"*181), ("article","<script>"),
    ("table","内存|存储\n8GB"), ("table","型号|型号\nA|B"),
    ("case","问题：未知"), ("case",CASE+"\n原因：重复"), ("case",CASE+"\n电话：13800000000"),
    ("policy","甲"*181), ("article","\n\n".join(f"第{i}段" for i in range(51)))
])
def test_invalid_records(lib, kind, body):
    with pytest.raises(ValueError):
        lib.submit(draft(kind,body),10,0)
    assert not lib.overview()["jobs"]


def test_service_search_scope_and_review(lib):
    job = publish(lib,draft("case",CASE))
    assert len(lib.preview(job)) == 4 and lib.preview(job)[0]["parent"] == CASE
    assert find("网点漏扫",kind="case")[0]["text"] == CASE
    assert find("网点漏扫",public=True) == find("网点漏扫",public=True,kind="case") == []
    assert not snapshot("revit","2099","windows")
    policy = draft("policy",POLICY)
    pending = lib.submit(policy,10,0)
    assert worker.process_one(lib)
    assert not find("上门取件",public=True)
    lib.decide(pending,"publish",0,11)
    hits = find("上门取件 偏远地区",public=True)
    assert len(hits)==1 and hits[0]["text"] == POLICY
    assert find("上门取件",topic="repair") == []
    assert "body" not in lib.overview()["jobs"][0]


def test_faq_revision_reuses_question_vector_only(lib):
    publish(lib,draft())
    publish(lib,draft(body="新答复。"),1)
    assert lib.overview()["jobs"][0]["built"] == 0
    assert [r["text"] for r in find("退货物流",public=True)] == ["新答复。"]


@pytest.mark.parametrize("path",["lookup","split","suggest"])
def test_staff_only(path):
    assert TestClient(app).post("/api/admin/knowledge/"+path,json={}).status_code == 401


@pytest.mark.anyio
async def test_local_intake_and_guard(monkeypatch):
    monkeypatch.delenv("SALEGENT_INTAKE_MODEL",raising=False)
    assert (await intake.suggest(intake.Intake(kind="case",text=CASE)))["body"] == CASE
    with pytest.raises(ValueError,match="未启用"):
        await intake.suggest(intake.Intake(kind="case",text=CASE,use_model=True))
    infer = AsyncMock()
    monkeypatch.setattr(intake,"infer",infer)
    with pytest.raises(ValueError,match="移除"):
        await intake.suggest(intake.Intake(kind="case",text="user@example.org",use_model=True))
    infer.assert_not_awaited()
    data = await intake.suggest(intake.Intake(kind="guide",text="Revit 2026 硬盘空间"))
    assert data["product"]=="Revit" and data["release"]=="2026"
    assert "product" not in intake.metadata("Revit 和 Unity")


@pytest.mark.anyio
async def test_mocked_model_selects_exact_lines(monkeypatch):
    monkeypatch.setenv("SALEGENT_INTAKE_MODEL","mock")
    monkeypatch.setenv("SALEGENT_INTAKE_API_KEY","mock")
    monkeypatch.setenv("SALEGENT_INTAKE_BASE_URL","http://127.0.0.1:1/v1")
    factory = MagicMock()
    monkeypatch.setattr(intake,"AsyncOpenAI",factory)
    result = SimpleNamespace(content=json.dumps(dict(topic="shipping",lines={"问题":1,"原因":4,"排查":2,"处理":3})))
    create = AsyncMock(return_value=SimpleNamespace(choices=[SimpleNamespace(message=result)]))
    factory.return_value.__aenter__.return_value.chat.completions.create = create
    data = await intake.suggest(intake.Intake(kind="case",use_model=True,
        text="用户：退货物流未更新\n客服：核实揽件记录\n\n客服：补录物流信息\n网点漏扫"))
    create.assert_awaited_once()
    assert data["body"] == CASE and data["topic"]=="shipping"


@pytest.mark.anyio
@pytest.mark.parametrize("lines",[{},{"问题":1,"原因":1},{"原因":999},{"其他":1}])
async def test_reject_missing_or_invalid_lines(monkeypatch, lines):
    monkeypatch.setattr(intake,"infer",AsyncMock(return_value=intake.Suggestion(lines=lines)))
    with pytest.raises(ValueError):
        await intake.suggest(intake.Intake(kind="case",text=CASE,use_model=True))


@pytest.mark.anyio
async def test_guest_agent_and_withdrawal(lib):
    job = publish(lib,draft())
    key = f"svc_{job}_0"
    model = AsyncMock(side_effect=[call("search_support",query="退货物流"),call("cite_guide",ids=[key])])
    reply = await run_agent_turn("退货物流在哪看？",OrderTools(None),model,shopping=Shopping(None,False,None,[]))
    assert draft().body in reply["answer"] and draft().title in reply["answer"]
    tool = support_tool()
    await tool.execute(Ask(query="退货物流"))
    lib.decide(job,"withdraw",1,11)
    assert (await tool.followup["cite_guide"].execute(Select(ids=[key]))).code=="guide_unavailable"


def test_staff_table_does_not_hide_second_matching_row(lib):
    publish(lib,draft("table","型号|内存\nA|16 GB\nB|32 GB",title="设备规格"))
    assert {hit["heading"] for hit in find("内存")} == {"A", "B"}
    assert find("内存",public=True) == []


@pytest.mark.anyio
async def test_support_repair_uses_current_schema(lib):
    job = publish(lib,draft())
    search = call("search_support",query="退货物流")
    model = AsyncMock(side_effect=[search,search,call("cite_guide",ids=[f"svc_{job}_0"])])
    reply = await run_agent_turn("退货物流在哪看？",OrderTools(None),model,shopping=Shopping(None,False,None,[]))
    assert draft().body in reply["answer"]
    repair = model.call_args_list[-1].args[0][0]["content"]
    assert "ids" in repair and "items" not in repair


@pytest.mark.anyio
async def test_model_cannot_swap_existing_labels_or_override_version(monkeypatch):
    proposed = intake.Suggestion(lines={"问题":2,"原因":1,"排查":3,"处理":4},release="2099")
    monkeypatch.setattr(intake,"infer",AsyncMock(return_value=proposed))
    with pytest.raises(ValueError,match="已有字段"):
        await intake.suggest(intake.Intake(kind="case",text=CASE,use_model=True))
    result = await intake.suggest(intake.Intake(kind="guide",text="Revit 2026 安装空间",use_model=True))
    assert "release" not in result


@pytest.mark.anyio
async def test_support_evidence_serialization_and_role(lib):
    from app.rag.evidence import AUDIT_ROLE
    tool = support_tool()
    empty = await tool.invoke(Ask(query="zzqqvv"))
    observation = empty.observation()
    assert observation["issue"] == "no_reference"
    assert observation["data"]["passage_count"] == 0
    assert observation["data"]["passages"] == []
    publish(lib,draft())
    tool = support_tool()
    packet = await tool.invoke(Ask(query="退货物流"))
    assert packet.data["passage_count"] == len(packet.data["passages"]) > 0
    assert tool.followup["cite_guide"].stage_prompt.startswith(AUDIT_ROLE)


def test_product_faq_preserves_source_and_normalizes_model_for_search(lib, monkeypatch):
    doc = draft(title="ThinkPad X13 Gen 4 与 FA607PI", topic="product")
    assert index_text(doc, doc.title, doc.body) == "thinkpad x13 gen 4 与 fa607pi"
    publish(lib, doc)
    from app.knowledge import service_docs
    original = service_docs.retrieval.rank_candidates
    queries = []

    def observe(query, *args):
        queries.append(query)
        return original(query, *args)

    monkeypatch.setattr(service_docs.retrieval, "rank_candidates", observe)
    assert find("FA607PI", public=True)[0]["title"] == doc.title
    assert queries == ["fa607pi"]
