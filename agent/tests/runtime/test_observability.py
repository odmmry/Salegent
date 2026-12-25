"""确认冲突告警的口径及链路日志的隐私边界。"""
import logging
import httpx
import pytest

from app.infrastructure import observability as obs
from app.api import chat as chat_api
from app.session.store import ChatSessions, StaleSession
from app.main import app
from app.session.context import ChatContext


def test_conflict_is_not_every_stale_session(tmp_path, caplog):
    db = ChatSessions(tmp_path / "demo.db")
    count = obs.conflicts._value.get()
    key = db.commit(None, "owner", 0, ChatContext(), {"question":"sensitive"})
    with pytest.raises(StaleSession):
        db.load(key, ["someone"])
    assert obs.conflicts._value.get() == count
    with pytest.raises(StaleSession):
        db.commit(key, "owner", 0, ChatContext(), {"question":"sensitive"})
    assert obs.conflicts._value.get() == count + 1
    assert "session_revision_conflict" in caplog.text
    assert key not in caplog.text and "sensitive" not in caplog.text


@pytest.mark.anyio
async def test_trace_and_metrics(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(chat_api, "sessions", ChatSessions(tmp_path/"chat.db"))
    caplog.set_level(logging.INFO, logger="uvicorn.error.salegent")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/user/agent/chat",
                    json={"continuation":"no-such-private-session","question":"not-for-logs"})
        assert response.status_code == 409
        current = response.headers["x-trace-id"]
        assert len(current) == 32 and current in caplog.text
        metrics = (await client.get("/metrics")).text
        assert 'salegent_request_seconds_count{endpoint="chat",outcome="rejected"}' in metrics
        assert current not in metrics
        for secret in ("no-such-private-session","not-for-logs"):
            assert secret not in metrics + caplog.text
