"""回归样本只能使用测试专用资料库，避免员工新发布的资料影响基线。"""
from functools import partial

import httpx
import pytest
from app.knowledge import client
from app.knowledge.main import app as knowledge_app


@pytest.fixture(autouse=True)
def isolate_guides(monkeypatch, tmp_path):
    # 与线上共用 HTTP 契约，测试请求只发往隔离的 ASGI 应用。
    monkeypatch.setattr(client, "search", partial(client.search, transport=httpx.ASGITransport(app=knowledge_app)))
    monkeypatch.setenv("SALEGENT_GUIDE_DB", str(tmp_path / "supplements.sqlite3"))
    monkeypatch.setattr(client, "support", partial(client.support, transport=httpx.ASGITransport(app=knowledge_app)))
