"""知识任务、发布一致性与实际检索。各测试使用临时文件，不改商城资料。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from types import SimpleNamespace
import json

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.rag.consult import Consultation, GuideRequest, Citation
from app.rag import retrieval
from app.knowledge import worker, api
from app.knowledge.document import Draft, split
from app.knowledge.store import Library, Conflict, connection
from app.knowledge.snapshot import snapshot
from app.knowledge.main import app


def draft(**changes):
    fields = dict(product="Revit", release="2099", platform="all", title="模拟安装说明", topic="storage",
                  url="https://www.autodesk.com/", reviewed=date.today().isoformat(),
                  expires=(date.today()+timedelta(days=7)).isoformat(),
                  body="## 磁盘空间\n安装目录预留 51 GB。\n\n## 项目目录\n项目文件需额外空间。")
    return Draft(**{**fields, **changes})


@pytest.fixture
def lib(tmp_path, monkeypatch):
    monkeypatch.setenv("SALEGENT_GUIDE_DB", str(tmp_path/"test.sqlite3"))
    model = SimpleNamespace(tokenizer=SimpleNamespace(encode=lambda _: SimpleNamespace(overflowing=[])),
                            encode=lambda texts: np.ones((len(texts), 4)))
    monkeypatch.setattr(worker, "encoder", lambda: model)
    monkeypatch.setattr(worker, "signature", lambda: "test")
    monkeypatch.setattr(retrieval,"encoder",lambda:None)
    return Library()


def ready(lib, base=0, **changes):
    job = lib.submit(draft(**changes), 10, base)
    assert worker.process_one(lib)
    return job


@pytest.mark.parametrize("fields",[
    dict(url="https://www.autodesk.com.other.org/"),
    dict(url="https://www.autodesk.com@other.org/"),
    dict(product="other"), dict(topic="other"), dict(platform="mac"),
    dict(release="2099beta"), dict(expires=date.today().isoformat()),
    dict(reviewed="2999-01-01"), dict(release="2026",topic="ram"),
])
def test_invalid_scope_or_overwrite(lib, fields):
    with pytest.raises(ValueError):
        lib.submit(draft(**fields), 10, 0)
    assert not lib.overview()["jobs"]


def test_split_deduplicates_and_never_silently_truncates():
    assert split(draft(body="# 硬盘\n一个要求。\n\n一个要求。")) == [("硬盘","一个要求。")]
    for text in ["# 只有标题", "字"*181, "| 名称 | 数据 |", "<b>内存</b>"]:
        with pytest.raises(ValueError):
            split(draft(body=text))


def test_concurrent_identical_submissions_and_one_claim(lib):
    with ThreadPoolExecutor(6) as pool:
        ids = list(pool.map(lambda _:lib.submit(draft(),10,0), range(12)))
        claims = list(pool.map(lambda _:lib.claim(), range(6)))
    assert len(set(ids)) == 1
    assert sum(bool(c) for c in claims) == 1


def test_dead_worker_loses_ownership_and_old_result_cannot_commit(lib):
    job = lib.submit(draft(),10,0)
    _,token,_ = lib.claim()
    with connection(lib.path, True) as db:
        db.execute("UPDATE jobs SET deadline=0")
    assert not lib.finish(job,token,error="超时")
    assert worker.process_one(lib)
    assert not lib.finish(job,token,error="迟到")
    assert lib.overview()["jobs"][0]["status"] == "ready"


def test_crash_limit_and_manual_retry(lib):
    job = lib.submit(draft(),10,0)
    for _ in range(3):
        assert lib.claim()
        with connection(lib.path, True) as db:
            db.execute("UPDATE jobs SET deadline=0")
    assert not lib.claim()
    assert lib.overview()["jobs"][0]["status"] == "failed"
    lib.decide(job,"retry",0,10)
    assert worker.process_one(lib)
    assert lib.overview()["jobs"][0]["status"] == "ready"


def test_two_reviewers_and_stale_draft(lib):
    one = ready(lib)
    two = ready(lib, title="另一版说明")
    def publish(job):
        try:
            lib.decide(job, "publish", 0, 11)
            return True
        except Conflict:
            return False
    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(publish, [one,two])) == 1
    old = next(j for j in lib.overview()["jobs"] if j["status"]=="ready")
    with pytest.raises(Conflict):
        lib.decide(old["id"], "publish", 1, 11)
    assert len(lib.overview()["events"]) == 1


def test_failure_rejection_and_expiry_are_not_published(lib,monkeypatch):
    current = ready(lib)
    lib.decide(current,"publish",0,11)
    other = ready(lib,1,title="不同稿件")
    lib.decide(other,"reject",1,11)
    with pytest.raises(Conflict):
        lib.decide(other,"publish",1,11)
    monkeypatch.setattr(worker, "encoder", lambda:None)
    failed = ready(lib,1,title="测试模型中断")
    with pytest.raises(Conflict):
        lib.decide(failed,"publish",1,11)
    assert snapshot("revit","2099",None).jobs == (current,)
    with connection(lib.path, True) as db:
        db.execute("UPDATE jobs SET draft=json_set(draft,'$.expires','2000-01-01') WHERE id=?",(current,))
    assert snapshot("revit","2099",None) is None
    lib.decide(current,"withdraw",1,11)
    with pytest.raises(ValueError):
        lib.decide(current,"restore",2,11)


@pytest.mark.anyio
async def test_publish_incremental_update_pin_rollback_and_withdraw(lib):
    async def search(c=None):
        c = c or Consultation("Revit 2099 安装磁盘空间要求",[])
        await c.search(GuideRequest(product="Revit",release="2099",query="磁盘空间"))
        return c
    a = ready(lib)
    assert not (await search()).offered
    lib.decide(a,"publish",0,11)
    in_flight = await search()
    assert f"kb_{a}_0" in in_flight.offered
    assert not snapshot("revit","2098",None)
    b = ready(lib,1,body=draft().body.replace("51","76"))
    assert lib.overview()["jobs"][0]["built"] == 1
    lib.decide(b,"publish",1,11)
    fresh = await search()
    assert "76 GB" in fresh.offered[f"kb_{b}_0"]["text"]
    assert (await fresh.select(Citation(ids=[f"kb_{a}_0"]))).code=="invalid_citation"
    assert "51 GB" in (await search(in_flight)).offered[f"kb_{a}_0"]["text"]
    pinned = dict(in_flight.offered)
    assert (await in_flight.select(Citation(ids=[f"kb_{a}_0"]))).code == "guide_unavailable"
    assert not in_flight.offered and not in_flight.cited
    lib.decide(a,"restore",2,11)
    assert (await search()).offered == pinned
    lib.decide(a,"withdraw",3,11)
    assert not (await search()).offered


@pytest.mark.anyio
@pytest.mark.parametrize("change", ["withdraw", "expire", "timeout"])
async def test_publication_must_be_current_when_cited(lib, monkeypatch, change):
    from app.knowledge import client
    job = ready(lib)
    lib.decide(job, "publish", 0, 11)
    turn = Consultation("Revit 2099 安装磁盘空间要求", [])
    args = GuideRequest(product="Revit", release="2099", query="磁盘空间")
    await turn.search(args)
    key = f"kb_{job}_0"
    assert key in turn.offered
    if change == "withdraw":
        lib.decide(job, "withdraw", 1, 11)
    elif change == "expire":
        with connection(lib.path, True) as db:
            db.execute("UPDATE jobs SET draft=json_set(draft,'$.expires','2000-01-01') WHERE id=?", (job,))
    else:
        async def offline(request):
            assert request.revision
            raise client.KnowledgeUnavailable("timeout")
        monkeypatch.setattr(client, "search", offline)
    result = await turn.select(Citation(ids=[key]))
    assert result.code == "guide_unavailable"
    assert not turn.cited and not turn.offered and not turn.snapshots
    assert (await turn.search(args)).code == "guide_unavailable"


def test_real_model_incremental_embeddings(tmp_path,monkeypatch):
    if not retrieval.encoder():
        pytest.skip("未准备本地权重")
    monkeypatch.setenv("SALEGENT_GUIDE_DB",str(tmp_path/"real.sqlite3"))
    store = Library()
    a = ready(store)
    store.decide(a,"publish",0,11)
    extra = snapshot("revit","2099",None)
    result = retrieval.rankings("安装要预留多少硬盘", "revit","2099", supplement=extra)
    assert set(result["dense"]) == set(extra.docs) and len(result["dense"]) == 2


def test_staff_endpoint_and_no_customer_access(lib):
    with TestClient(app) as client:
        url = "/api/admin/knowledge"
        assert client.get(url).status_code == 401
        try:
            app.dependency_overrides[api.staff] = lambda: dict(id=10,role="OPERATOR")
            params=dict(draft=draft().model_dump(),revision=0)
            job=client.post(url,json=params).json()["id"]
            assert worker.process_one(lib)
            action=dict(action="publish",revision=0)
            assert client.post(f"{url}/{job}",json=action).status_code == 403
            app.dependency_overrides[api.staff] = lambda: dict(id=11,role="ADMIN")
            assert client.post(f"{url}/{job}",json=action).status_code == 200
            assert client.post(f"{url}/{job}",json=action).status_code == 409
        finally:
            app.dependency_overrides.pop(api.staff,None)


@pytest.mark.parametrize("first,second", [("windows","all"),("all","mac")])
def test_overlapping_platforms_cannot_publish_together(lib, first, second):
    scope = dict(product="Unity",release="9.9",url="https://docs.unity3d.com/test")
    old = ready(lib,platform=first,**scope)
    new = ready(lib,platform=second,**scope)
    lib.decide(old,"publish",0,11)
    with pytest.raises(Conflict, match="重叠"):
        lib.decide(new,"publish",0,11)
    lib.decide(old,"withdraw",1,11)
    lib.decide(new,"publish",0,11)
    with pytest.raises(Conflict, match="重叠"):
        lib.decide(old,"restore",2,11)


def test_failed_job_cannot_retry_across_new_publication(lib,monkeypatch):
    good = ready(lib)
    monkeypatch.setattr(worker, "encoder", lambda: None)
    failed = ready(lib,title="另一份稿件")
    lib.decide(good,"publish",0,11)
    with pytest.raises(Conflict, match="重新提交"):
        lib.decide(failed,"retry",1,10)


def test_only_text_submissions_are_accepted(lib):
    fields = draft().model_dump()
    pages = dict(total=1, sha256="7"*64, pages=[dict(number=1, text="安装需要 51 GB。")])
    app.dependency_overrides[api.staff] = lambda: dict(id=10, role="OPERATOR")
    try:
        with TestClient(app) as client:
            for changes in (dict(body="  "), dict(pdf=pages, body=""), dict(pdf=pages)):
                result = client.post("/api/admin/knowledge", json=dict(draft=fields | changes, revision=0))
                assert result.status_code == 422
    finally:
        app.dependency_overrides.pop(api.staff, None)
    assert not lib.overview()["jobs"]


def test_legacy_queue_does_not_block_text_or_leak_pages(lib):
    old = lib.submit(draft(title="旧版分页稿"), 10, 0)
    text = lib.submit(draft(), 10, 0)
    with connection(lib.path, True) as db:
        for job, pdf in [(old, {"pages":[{"number":1,"text":"旧摘录"}]}), (text, None)]:
            fields = json.loads(db.execute("SELECT draft FROM jobs WHERE id=?", (job,)).fetchone()[0])
            fields["pdf"] = pdf
            if pdf:
                fields["body"] = ""
            db.execute("UPDATE jobs SET draft=? WHERE id=?", (json.dumps(fields), job))
    assert worker.process_one(lib)
    jobs = {j["id"]:j for j in lib.overview()["jobs"]}
    assert all("pdf" not in j for j in jobs.values())
    assert jobs[old]["status"] == "rejected" and "文本" in jobs[old]["error"]
    assert jobs[text]["status"] == "ready"
    lib.decide(text, "publish", 0, 11)
    assert lib.preview(text)[0]["page"] is None


def test_legacy_publication_retains_evidence_and_version_controls(lib):
    job = ready(lib)
    lib.decide(job, "publish", 0, 11)
    saved = draft().model_dump()
    saved.update(pdf={"pages":[{"number":2, "text":saved["body"]}]}, body="")
    with connection(lib.path, True) as db:
        db.execute("UPDATE jobs SET draft=? WHERE id=?", (json.dumps(saved), job))
        db.execute("UPDATE chunks SET page=2 WHERE job=?", (job,))
    assert "pdf" not in lib.overview()["jobs"][0]
    lib.decide(job, "withdraw", 1, 11)
    assert snapshot("revit", "2099", None) is None
    lib.decide(job, "restore", 2, 11)
    doc = snapshot("revit", "2099", None).docs[f"kb_{job}_0"]
    assert doc["page"] == 2 and doc["url"].endswith("#page=2")


def test_upgrade_existing_db_keeps_old_chunks(lib):
    original=ready(lib)
    lib.decide(original,"publish",0,11)
    with connection(lib.path,True) as db:
        db.execute("ALTER TABLE chunks DROP COLUMN page")
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda _:Library(lib.path),range(3)))
    assert lib.preview(original)[0]["page"] is None
    assert "page" not in snapshot("revit","2099",None).docs[f"kb_{original}_0"]


@pytest.mark.anyio
async def test_rewrite_after_withdrawal_invalidates_whole_turn(lib):
    job = ready(lib)
    lib.decide(job, "publish", 0, 11)
    question = "Revit 2099 安装磁盘空间要求"
    turn = Consultation(question, [])
    query = GuideRequest(product="Revit", release="2099", query="磁盘空间")
    await turn.search(query)
    key = f"kb_{job}_0"
    assert key in turn.offered
    lib.decide(job, "withdraw", 1, 11)
    changed = await turn.search(query.model_copy(update={"query": "安装目录"}))
    assert changed.code == "guide_unavailable"
    assert (await turn.search(query)).code == "guide_unavailable"
    assert not turn.offered and not turn.cited
    assert (await turn.select(Citation(ids=[key]))).code == "invalid_citation"
    assert (await Consultation(question, []).search(query)).code == "no_reference"


@pytest.mark.anyio
async def test_grouped_publication_is_rechecked_before_exposing_merged_evidence(lib, monkeypatch):
    from app.infrastructure import observability as obs
    events = []
    monkeypatch.setattr(obs, "event", lambda name, **fields: events.append((name, fields)))
    from app.rag.guide_groups import GroupedConsultation, Plan, Need, Choice, Selection
    job = ready(lib)
    lib.decide(job, "publish", 0, 11)
    turn = GroupedConsultation("Revit 2099 磁盘空间和项目目录要求", [])
    packet = await turn.start(Plan(product="Revit", release="2099",
                                  parts=[Need(quote=s, query=s) for s in ("磁盘空间", "项目目录")]))
    assert f"kb_{job}_0" in packet["tasks"][0]["candidates"]
    assert f"kb_{job}_1" in packet["tasks"][1]["candidates"]
    lib.decide(job, "withdraw", 1, 11)
    outcome = await turn.choose(Selection(items=[Choice(part=i+1, ids=[f"kb_{job}_{i}"]) for i in range(2)]))
    assert outcome.code == "guide_unavailable" and not turn.cited
    assert await turn.recover() is None
    coverage = [data for name, data in events if name == "guide_coverage"]
    assert [(e["covered"], e["gaps"]) for e in coverage] == [(0, 2)]
