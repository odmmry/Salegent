"""经真实 OpenAI SDK 和 ASGI 入口测试，不调用外部模型或商城。"""
import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from openai import AsyncOpenAI

from app.api import chat, streaming
from app.main import app
from app.session.runs import RunJournal
from app.session.store import ChatSessions, StaleSession

pytestmark = pytest.mark.anyio
ROOT = "/api/user/agent"
URL = ROOT + "/chat"
ACCEPT = {"accept": "text/event-stream"}


def events(response):
    assert response.status_code == 200, response.text
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]


def frame(delta=None, finish=None):
    return dict(id="stream", object="chat.completion.chunk", created=1, model="test",
                choices=[dict(index=0, delta=delta or {}, finish_reason=finish)])


class Fragments(httpx.AsyncByteStream):
    def __init__(self, pieces):
        self.pieces = pieces
        self.closed = asyncio.Event()

    async def __aiter__(self):
        for part in self.pieces:
            if isinstance(part, asyncio.Event):
                await part.wait()
                continue
            chunk = frame({"content": part}) if isinstance(part, str) else part
            data = ("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode()
            yield data[:-6]
            yield data[-6:]
        yield b"data: [DONE]\n\n"

    async def aclose(self):
        self.closed.set()


@pytest.fixture
async def lab(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", "local-mock")
    monkeypatch.setenv("OPENAI_MODEL_ID", "test")
    monkeypatch.setenv("SALEGENT_MODEL_STREAM", "true")
    monkeypatch.setattr(chat, "sessions", ChatSessions(tmp_path/"stream.db"))
    requests, replies = [], []

    def provide(request):
        body = json.loads(request.content)
        assert body["stream"] and body["stream_options"]["include_usage"]
        requests.append(body)
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=replies.pop(0))

    def model(**kwargs):
        return AsyncOpenAI(http_client=httpx.AsyncClient(transport=httpx.MockTransport(provide)), **kwargs)
    monkeypatch.setattr(chat, "AsyncOpenAI", model)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        await client.post(ROOT+"/identity")
        body = dict(question="你好", client_request_id=str(uuid4()))
        key = body["client_request_id"]
        journal = RunJournal(chat.sessions, "guest:"+client.cookies["SALEGENT_CHAT"], key)
        yield client, requests, replies, body, ROOT+"/runs/"+key, journal
    await streaming.shutdown()


async def wait_for_event(journal):
    async with asyncio.timeout(3):
        while True:
            row = await asyncio.to_thread(journal.read, 0)
            if row and row["events"]:
                return row
            assert not row or row["status"] == "running", row
            await asyncio.sleep(.01)


async def test_live_preview_reconnect_and_replay(lab):
    client, calls, replies, body, run, journal = lab
    release = asyncio.Event()
    replies.append(Fragments([frame({"reasoning_content":"不可展示"}), "你好", "！", release,
                              "想看什么？", frame(finish="stop"),
                              dict(id="x", model="test", object="chat.completion.chunk", created=1,
                                   choices=[], usage=dict(prompt_tokens=130, completion_tokens=9, total_tokens=139))]))
    original = asyncio.create_task(client.post(URL, headers=ACCEPT, json=body))
    row = await wait_for_event(journal)
    assert row["events"] == [{"type":"preview", "text":"你好！"}]
    assert not original.done()
    duplicate = asyncio.create_task(client.post(URL, headers=ACCEPT, json=body))
    resumed = asyncio.create_task(client.get(run+"/events?after=1"))
    assert (await client.post(URL, headers=ACCEPT, json=dict(body,question="别的"))).status_code == 409
    assert (await client.get(run+"/events?after=3")).status_code == 409
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as other:
        await other.post(ROOT+"/identity")
        assert (await other.get(run+"/events")).status_code == 404
        assert (await other.post(run+"/cancel")).status_code == 404
    release.set()
    first, second, third = await asyncio.gather(original, duplicate, resumed)
    assert "不可展示" not in first.text and events(first)[0]["type"] == "preview"
    assert "id: 1\n" not in third.text
    terminal = events(first)[-1]
    assert terminal["type"] == "final" and terminal["result"]["answer"] == "你好！想看什么？"
    assert terminal["trace"] == first.headers["x-run-trace"]
    assert terminal == events(second)[-1] == events(third)[-1]
    assert events(await client.get(run+"/events")) == [terminal]
    assert (await client.post(run+"/cancel")).json()["status"] == "done"
    assert (await client.post(URL, json=body)).json() == terminal["result"]
    assert len(calls) == 1 and journal.read(0)["events"] == []
    metrics = (await client.get("/metrics")).text
    assert 'salegent_stream_latency_seconds_count{stage="feedback"}' in metrics
    assert 'salegent_model_ttft_seconds_count' in metrics


@pytest.mark.parametrize("remote", [False, True])
async def test_cancel_aborts_inflight_model_and_prevents_commit(lab, remote):
    client, calls, replies, body, run, journal = lab
    stream = Fragments(["你好！", asyncio.Event(), frame(finish="stop")])
    replies.append(stream)
    pending = asyncio.create_task(client.post(URL, headers=ACCEPT, json=body))
    await wait_for_event(journal)
    if remote:
        # 模拟另一实例写入取消状态，此处无本地 Task 可直接取消。
        assert journal.finish("cancelled") == "cancelled"
    else:
        assert (await client.post(run+"/cancel")).json() == {"status":"cancelled"}
    assert events(await asyncio.wait_for(pending, 3))[-1] == {"type":"cancelled"}
    await asyncio.wait_for(stream.closed.wait(), 2)
    assert events(await client.post(URL, headers=ACCEPT, json=body)) == [{"type":"cancelled"}]
    assert len(calls) == 1
    with chat.sessions.connection() as db:
        assert db.execute("select count(*) from chats").fetchone()[0] == 0
        assert db.execute("select count(*) from receipts").fetchone()[0] == 0


async def test_tool_fragments_and_suppressed_business_text(lab):
    client, calls, replies, body, run, journal = lab
    def tool(name, text, **extra):
        return frame({"tool_calls":[dict(index=0, function=dict(name=name, arguments=text), **extra)]})
    release = asyncio.Event()
    replies.extend([
        Fragments([tool("update_", '{"budget_', id="internal-id", type="function"),
                   tool("needs", 'yuan":6000}'), frame(finish="tool_calls")]),
        Fragments(["好的。", release, frame(finish="stop")])
    ])
    original = asyncio.create_task(client.post(URL, headers=ACCEPT, json=dict(body, question="预算六千")))
    row = await wait_for_event(journal)
    assert row["events"] == [dict(type="progress", label="正在更新选购条件")]
    release.set()
    res = await original
    assert "internal-id" not in res.text and "budget_yuan" not in res.text
    assert all(e["type"] != "preview" for e in events(res))
    assert events(res)[-1]["result"]["tools"] == ["update_needs"]
    assert len(calls) == 2
    assert any(m.get("tool_call_id") == "internal-id" for m in calls[1]["messages"])


async def test_no_unverified_preview_or_partial_receipt(lab):
    client, calls, replies, body, run, journal = lab
    replies.append(Fragments(["售价 100 元。","库存 12 件。"]))
    res = await client.post(URL, headers=ACCEPT, json=body)
    assert "100" not in res.text and "库存" not in res.text
    assert events(res)[-1]["type"] == "error" and events(res)[-1]["status"] == 503
    assert journal.read(0)["seq"] == 0
    with chat.sessions.connection() as db:
        assert db.execute("select count(*) from chats").fetchone()[0] == 0


async def test_stale_run_cannot_commit(lab):
    client, calls, replies, body, run, journal = lab
    assert journal.reserve("r", "f", "trace")
    assert journal.finish("cancelled") == "cancelled"
    _, _, context = await chat.resume(None, None, client.cookies["SALEGENT_CHAT"])
    with pytest.raises(StaleSession):
        chat.sessions.commit(None, journal.binding, 0, context, {}, receipt=("r","f",{}), run_key=journal.key)
    with chat.sessions.connection() as db:
        assert not db.execute("select * from chats").fetchone()


async def test_account_revalidated_and_old_receipt_cannot_revive_cards(lab, monkeypatch):
    client, calls, replies, body, run, journal = lab

    async def owner(token):
        return token

    monkeypatch.setattr(chat, "plan_owner", owner)
    client.cookies.set("SALEGENT_ACCESS", "first")
    replies.extend([Fragments(["你好！", frame(finish="stop")]), Fragments(["请继续。", frame(finish="stop")])])
    first = events(await client.post(URL, headers=ACCEPT, json=body))[-1]
    assert first["type"] == "final"
    client.cookies.set("SALEGENT_ACCESS", "second")
    assert (await client.get(run+"/events")).status_code == 404
    assert (await client.post(run+"/cancel")).status_code == 404
    client.cookies.set("SALEGENT_ACCESS", "first")
    assert events(await client.get(run+"/events")) == [first]
    second = dict(question="继续", client_request_id=str(uuid4()), continuation=first["result"]["continuation"])
    assert events(await client.post(URL, headers=ACCEPT, json=second))[-1]["type"] == "final"
    assert events(await client.get(run+"/events"))[-1]["status"] == 409


async def test_abandoned_run_expires_without_restarting_model(lab):
    client, calls, replies, body, run, journal = lab
    journal.reserve("r", "f", "trace")
    journal.append(dict(type="preview", text="临时回复。"))
    with chat.sessions.connection() as db:
        db.execute("UPDATE stream_runs SET created=created-?", (journal.max_seconds + 1,))
    res = events(await client.get(run+"/events"))
    assert len(res) == 1 and res[0]["type"] == "error" and res[0]["status"] == 503
    with chat.sessions.connection() as db:
        db.execute("UPDATE stream_runs SET created=created-?", (journal.retention,))
    assert (await client.get(run+"/events")).status_code == 404
    assert not calls


async def test_optional_nonstream_model_and_json_to_sse_replay(lab, monkeypatch):
    client, calls, replies, body, run, journal = lab
    monkeypatch.setenv("SALEGENT_MODEL_STREAM","false")

    def complete(request):
        assert not json.loads(request.content).get("stream")
        calls.append(request)
        return httpx.Response(200, json=dict(id="ok", model="test", created=1, object="chat.completion",
                              choices=[dict(index=0, finish_reason="stop", message=dict(role="assistant",content="好的。"))]))

    def model(**kwargs):
        return AsyncOpenAI(http_client=httpx.AsyncClient(transport=httpx.MockTransport(complete)), **kwargs)

    monkeypatch.setattr(chat, "AsyncOpenAI", model)
    original = (await client.post(URL, json=body)).json()
    assert original["answer"] == "好的。"
    assert events(await client.post(URL, headers=ACCEPT, json=body))[-1]["result"] == original
    assert len(calls) == 1
    other = dict(body, client_request_id=str(uuid4()))
    assert events(await client.post(URL, headers=ACCEPT, json=other))[-1]["type"] == "final"
    assert len(calls) == 2
