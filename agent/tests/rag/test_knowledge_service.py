"""跨进程边界上的契约、故障与顾客回复。"""
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from app.knowledge import client
from app.knowledge.contract import SEARCH_PATH, SearchRequest
from app.knowledge.search import retrieve
from app.session.context import ChatContext
from tests.runtime.test_feedback import call, say, turn

pytestmark = pytest.mark.anyio
query = SearchRequest(product="inventor", release="2026", platform=None, query="安装空间", required=[])


@pytest.mark.parametrize("fault", ["timeout", "refused", "changed", "bad_gateway", "bad_json"])
async def test_transport_errors(fault):
    def handle(req):
        assert req.method == "POST" and req.url.path == SEARCH_PATH
        assert json.loads(req.content) == query.model_dump()
        assert not ({"cookie", "authorization", "x-api-key"} & set(req.headers))
        if fault == "timeout":
            raise httpx.ReadTimeout("timeout")
        if fault == "refused":
            raise httpx.ConnectError("connection refused")
        return httpx.Response({"changed":409, "bad_gateway":502, "bad_json":200}[fault], text="not json")

    reason = {"changed":"revision_changed", "timeout":"timeout", "bad_json":"invalid_response"}.get(fault, "unavailable")
    with pytest.raises(client.KnowledgeUnavailable, match=reason):
        await client.search(query, transport=httpx.MockTransport(handle))


@pytest.mark.parametrize("patch", [{"release":"2099"}, {"url":"https://example.org"}, {"topics":["unknown"]},
                                    {"platform":"mac"}, {"product":"Revit"}, {"debug":"other"}])
async def test_reject_out_of_scope_passages(patch):
    response = retrieve(query).model_dump()
    response["passages"][0].update(patch)
    with pytest.raises(client.KnowledgeUnavailable, match="invalid_response"):
        await client.search(query, transport=httpx.MockTransport(lambda _: httpx.Response(200, json=response)))


async def test_unreadable_store_is_not_an_empty_search():
    Path(os.environ["SALEGENT_GUIDE_DB"]).write_bytes(b"not a sqlite database")
    with pytest.raises(client.KnowledgeUnavailable, match="unavailable"):
        await client.search(query)


@pytest.mark.parametrize("claim", ["Inventor 不支持这款设备。", "需要 999GB 内存。", "支持。"])
async def test_unavailable_guide_cannot_substantiate_a_claim(monkeypatch, claim):
    search = AsyncMock(side_effect=client.KnowledgeUnavailable("timeout"))
    monkeypatch.setattr(client, "search", search)
    result, _ = await turn(ChatContext(), "Inventor 2026 安装需要多少空间？",
                           call("search_guide", product="Inventor", release="2026", query="安装空间"),
                           say(claim), say(claim))
    search.assert_awaited_once()
    assert claim not in result["answer"] and "无法核实" in result["answer"]
    assert not result.get("evidence")


async def test_sparse_rewrite_does_not_change_revision(monkeypatch):
    from app.rag import retrieval
    monkeypatch.setattr(retrieval, "encoder", lambda: None)
    first = await client.search(query)
    assert first.passages and first.mode == "bm25"
    second = await client.search(query.model_copy(update={"query":"zzqqqqxyz", "revision":first.revision}))
    assert not second.passages and second.revision == first.revision


async def test_six_candidate_ceiling_and_per_request_limit():
    expanded = SearchRequest(**{**query.model_dump(), "limit": 6, "query": "Inventor 2026 处理器 内存 硬盘 显卡 表格 Windows"})
    result = await client.search(expanded)
    assert len(result.passages) == 6
    with pytest.raises(ValueError, match="候选数量异常"):
        result.check(query)
    with pytest.raises(ValueError):
        SearchRequest(**{**expanded.model_dump(), "limit": 7})


async def test_valid_response_must_match_pinned_revision_even_on_http_success():
    res = retrieve(query)
    stale = query.model_copy(update={"revision": "0" * 64})
    with pytest.raises(client.KnowledgeUnavailable, match="invalid_response"):
        await client.search(stale, transport=httpx.MockTransport(lambda _: httpx.Response(200, json=res.model_dump())))
