"""用可控单调时钟模拟账户余额故障。所有请求仅到达进程内的模型替身。"""
import asyncio
from unittest.mock import Mock
from uuid import uuid4

import httpx
from openai import APIStatusError, AsyncOpenAI
import pytest

from app.api import chat as chat_api
from app.infrastructure import observability as obs
from app.session.store import ChatSessions
from app.main import app
from app.model.availability import BalanceGuard, ModelPaused

CHAT = "/api/user/agent/chat"


@pytest.fixture
def guard(monkeypatch):
    now = [10.]
    breaker = BalanceGuard(clock=lambda: now[0])
    monkeypatch.setattr(chat_api,"balance",breaker)
    monkeypatch.setattr(obs,"balance_blocked",Mock())
    monkeypatch.setattr(obs,"balance_skips",Mock())
    return breaker,now


def refuse():
    response = httpx.Response(402,request=httpx.Request("POST","https://test.invalid"))
    raise APIStatusError("private",response=response,body={"code":"insufficient_balance_error"})


def fail(breaker):
    with pytest.raises(APIStatusError), breaker.permit():
        refuse()


@pytest.mark.parametrize("problem",[asyncio.CancelledError,TimeoutError,RuntimeError])
def test_incomplete_probe_releases_slot_but_does_not_mark_recovered(guard,problem):
    breaker,now=guard
    fail(breaker)
    now[0]+=59.5
    assert breaker.retry_after()==1
    with pytest.raises(ModelPaused), breaker.permit():
        pytest.fail("冷却期间不应请求模型")
    now[0]+=.5
    with pytest.raises(problem), breaker.permit():
        raise problem()
    assert not breaker.probing and breaker.retry_after()==60
    obs.balance_blocked.set.assert_called_with(1)
    now[0]+=60
    with breaker.permit():
        pass
    obs.balance_blocked.set.assert_called_with(0)
    assert breaker.retry_after()==0


def test_late_completions_cannot_override_new_generation(guard):
    breaker,now=guard
    with pytest.raises(APIStatusError), breaker.permit():
        with breaker.permit():
            fail(breaker)
        assert breaker.retry_after()==60  # 旧成功不能提早结束冷却
        now[0]+=60
        with breaker.permit():
            pass
        refuse()  # 更早开始的失败不能让已恢复的服务再次熔断
    assert breaker.retry_after()==0


@pytest.mark.anyio
async def test_only_one_probe_across_sessions_and_replay_keeps_original_receipt(guard,monkeypatch,tmp_path):
    breaker,now=guard
    monkeypatch.setattr(chat_api,"sessions",ChatSessions(tmp_path/"test.sqlite"))
    monkeypatch.setenv("OPENAI_MODEL_ID","local")
    monkeypatch.setenv("OPENAI_API_KEY","local")
    entered,release=asyncio.Event(),asyncio.Event()
    calls=[]
    async def upstream(req):
        calls.append(req)
        if len(calls)==2:
            return httpx.Response(402,json={"error":dict(code="insufficient_balance_error",message="private")})
        if len(calls)==3:
            entered.set()
            await release.wait()
        return httpx.Response(200,json=dict(id="local",object="chat.completion",created=1,model="local",
            choices=[dict(index=0,message=dict(role="assistant",content="可以继续。"),finish_reason="stop")]))
    monkeypatch.setattr(chat_api,"AsyncOpenAI",lambda **kw: AsyncOpenAI(**kw,base_url="http://localhost/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(upstream))))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://store") as client:
        first=dict(question="你好",client_request_id=uuid4().hex)
        response=await client.post(CHAT,json=first)
        key=response.json()["continuation"]
        second=dict(question="继续",continuation=key,client_request_id=uuid4().hex)
        failed=await client.post(CHAT,json=second)
        assert failed.status_code==503 and failed.headers["Retry-After"]=="60"
        assert failed.headers["X-Salegent-Assistant"]=="paused" and "private" not in failed.text
        assert (await client.post(CHAT,json=first)).json()==response.json()
        history=await client.post("/api/user/agent/history",json=dict(continuation=key))
        assert len(history.json()["turns"])==1
        now[0]+=10
        retry=await client.post(CHAT,json=second)
        assert retry.status_code==503 and retry.headers["Retry-After"]=="50" and len(calls)==2
        now[0]+=50
        probe=asyncio.create_task(client.post(CHAT,json=second))
        try:
            await asyncio.wait_for(entered.wait(),2)
            others=await asyncio.gather(*(client.post(CHAT,json=dict(question="你好",client_request_id=uuid4().hex))
                                          for _ in range(20)))
            assert all(r.status_code==503 and r.headers["Retry-After"]=="2" for r in others)
            assert len(calls)==3
        finally:
            release.set()
        recovered=await probe
        assert recovered.status_code==200 and breaker.retry_after()==0
        assert (await client.post(CHAT,json=second)).json()==recovered.json() and len(calls)==3
        history=await client.post("/api/user/agent/history",json=dict(continuation=key))
        assert [t["question"] for t in history.json()["turns"]]==["你好","继续"]
