"""历史列表、对话隔离、重登和旧页面冲突。模型与登录用测试替身，读写真实临时 SQLite。"""
from dataclasses import asdict
from copy import deepcopy
import json
import pytest

from app.session.store import ChatSessions, StaleSession
from app.session.context import ChatContext
from app.shopping.schemas import Needs
from tests.api.test_chat import say, call
from tests.tools.test_plan_memory import env, USER, OWNER, saved
from tests.shopping.test_product_attributes import shop, LIGHT, PULSE

pytestmark = pytest.mark.anyio
ROOT = "/api/user/agent/"
LIST, CHAT = ROOT+"conversations", ROOT+"chat"
DELETE, HISTORY = LIST+"/delete", ROOT+"history"
BINDING = "account:"+OWNER


async def test_relogin_and_explicit_history_only(env):
    client, db, identity, model, _ = env
    model.return_value = say("可以继续。")
    body = dict(question="给妈妈买粉色手表", client_request_id="one")
    first = (await client.post(CHAT,json=body)).raise_for_status().json()
    key = first["continuation"]
    client.cookies.set("SALEGENT_ACCESS","renewed")
    assert (await client.post(CHAT,json=body)).json()["continuation"] == key
    assert model.await_count == 1
    second = (await client.post(CHAT,json={"question":"我想买电脑"})).raise_for_status().json()
    assert second["continuation"] != key
    assert "粉色" not in str(model.call_args.args[0])
    assert db.recall(second["continuation"], BINDING, "粉色") == []
    page = await client.post(LIST,json={})
    assert page.headers["Cache-Control"] == "no-store"
    assert [item["title"] for item in page.json()["items"]] == ["我想买电脑","给妈妈买粉色手表"]
    assert (await client.post(HISTORY,json=dict(continuation=key))).json()["revision"] == 1
    reply = dict(continuation=key, expected_revision=1, question="继续刚才的话题",client_request_id="two")
    assert (await client.post(CHAT,json=reply)).json()["revision"] == 2
    messages, tools = model.call_args.args
    assert "粉色" in str(messages) and "我想买电脑" not in str(messages)
    assert "conversations" not in str(tools)
    assert (await client.post(CHAT,json=reply)).json()["revision"] == 2
    assert (await client.post(CHAT,json=dict(reply,client_request_id="stale"))).status_code==409
    event = dict(continuation=key, expected_revision=1, event=dict(sku="test",status="cancelled"))
    assert (await client.post(ROOT+"events",json=event)).status_code==409
    assert model.await_count == 3
    assert (await client.post(DELETE,json=dict(continuation=key,revision=1))).status_code == 409
    identity.return_value = dict(USER,id=999)
    assert (await client.post(LIST,json={})).json()["items"] == []
    assert (await client.post(LIST,json={"owner":OWNER})).status_code == 422
    for endpoint, data in [(HISTORY,{}),(CHAT,dict(question="继续")),(DELETE,dict(revision=2))]:
        assert (await client.post(endpoint,json=dict(continuation=key,**data))).status_code==409
    assert model.await_count == 3
    identity.return_value = USER
    plan = saved(db)
    assert (await client.post(DELETE,json=dict(continuation=key,revision=2))).json()=={"deleted":True}
    assert (await client.post(HISTORY,json=dict(continuation=key))).status_code == 409
    assert (await client.post(ROOT+"plan", json=dict(operation="get"))).json()["version"]==plan["version"]
    with db.connection() as conn:
        for table in ("turns","receipts"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table} WHERE chat=?", (key,)).fetchone()[0]==0
    with pytest.raises(StaleSession):
        db.commit(key,BINDING,2,ChatContext(),dict(question="不能复活"))
    assert len((await client.post(LIST,json={})).json()["items"])==1


async def test_legacy_and_guest_history(env):
    client, db, _, model, _ = env
    db.commit(None,"chat:signed",0,ChatContext(),dict(question="旧凭证"))
    db.commit(None,"chat:other",0,ChatContext(),dict(question="陌生凭证"))
    client.cookies.clear()
    model.return_value = say("你好。")
    guest = (await client.post(CHAT,json=dict(question="游客问题"))).json()["continuation"]
    assert (await client.post(LIST,json={})).status_code==401
    assert (await client.post(CHAT,json=dict(question="载入",plan_version="none"))).status_code==401
    client.cookies.set("SALEGENT_ACCESS","signed")
    assert [r["title"] for r in (await client.post(LIST,json={})).json()["items"]]==["旧凭证"]
    assert (await client.post(CHAT,json=dict(question="继续",continuation=guest))).status_code==200
    client.cookies.set("SALEGENT_ACCESS","new")
    assert len((await client.post(LIST,json={})).json()["items"])==2
    client.cookies.delete("SALEGENT_ACCESS")
    assert (await client.post(HISTORY,json=dict(continuation=guest))).status_code==409


async def test_tied_cursor_and_expiry(tmp_path,monkeypatch):
    db = ChatSessions(tmp_path/"chats.db", ttl=100)
    now = 1000
    monkeypatch.setattr("app.session.store.time.time",lambda:now)
    keys = [db.commit(None,BINDING,0,ChatContext(),dict(question="咨询"*40)) for _ in range(22)]
    now += 99
    a = db.conversations(BINDING)
    cursor = a["before"]
    b = db.conversations(BINDING,(cursor["expires"],cursor["continuation"]))
    assert len(a["items"])==20 and len(b["items"])==2 and not b["before"]
    assert [i["continuation"] for i in a["items"]+b["items"]]==sorted(keys,reverse=True)
    assert all(len(i["title"])==50 and i["updated"]==1000 for i in a["items"])
    now += 1
    assert db.conversations(BINDING)["items"]==[]


async def test_only_current_selection_survives_switch(shop):
    ctx = shop.context
    await shop.update_needs(Needs(category="smart_watch", budget_yuan=1200, filters=[LIGHT,PULSE], purpose="给妈妈"))
    ctx.cards,ctx.previews,ctx.seen,ctx.excluded_skus = [dict(sku="W")],["W"],["W"],["W0"]
    ctx.order_id="123"
    ctx.offer,ctx.adjustments={"test":1},{"v":1}
    before = deepcopy(asdict(ctx))
    invalid = await shop.update_needs(Needs(category="laptop",filters=[PULSE]))
    assert invalid.code == "invalid_filters" and asdict(ctx)==before
    await shop.update_needs(Needs(category="laptop",purpose="自己"))
    assert shop.needs()==dict(category="laptop",purpose="自己")
    assert not ctx.cards and not ctx.previews and not ctx.seen and not ctx.excluded_skus
    assert ctx.order_id=="123" and not ctx.offer and not ctx.adjustments
    assert "给妈妈" not in shop.references()
    await shop.update_needs(Needs(category="smart_watch"))
    assert shop.needs()==dict(category="smart_watch")


async def test_legacy_snapshot_keeps_active_selection_and_messages(tmp_path):
    db = ChatSessions(tmp_path/"legacy.db")
    ctx = ChatContext(budget=6000,category="laptop",history=[dict(role="user",content="给妈妈买手表")])
    key = db.commit(None,BINDING,0,ctx,dict(question="给妈妈买手表"))
    legacy = dict(asdict(ctx),previous_selections=[dict(category="smart_watch",budget=1200)])
    with db.connection() as conn:
        conn.execute("UPDATE chats SET snapshot=? WHERE id=?", (json.dumps(legacy),key))
    revision,loaded = db.load(key,[BINDING])
    assert loaded==ctx
    db.commit(key,BINDING,revision,loaded,dict(question="继续看电脑"))
    assert db.recall(key,BINDING,"手表")==["给妈妈买手表"]
    with db.connection() as conn:
        snapshot = conn.execute("SELECT snapshot FROM chats WHERE id=?", (key,)).fetchone()[0]
        assert "previous_selections" not in json.loads(snapshot)


async def test_same_category_reset_and_recall_from_current_chat(env):
    client, db, _, model, _ = env
    model.side_effect = [call("update_needs",budget_yuan=8000,purpose="自己办公"),say("知道了。"),
                         call("update_needs",reset=True,purpose="给妈妈"),say("好的。")]
    key = None
    for q in ["自己办公，预算八千","再给妈妈选一台"]:
        key = (await client.post(CHAT,json=dict(question=q,continuation=key))).raise_for_status().json()["continuation"]
    _,ctx = db.load(key,[BINDING])
    assert ctx.budget is None and ctx.requirements=={"purpose":"给妈妈"}
    model.side_effect = [call("recall",keyword="办公"),
                         call("update_needs",reset=True,purpose="自己办公",budget_yuan=6500), say("已调整。")]
    out = await client.post(CHAT,json=dict(question="回到我自己那件，改成六千五",continuation=key))
    assert out.status_code==200 and out.json()["tools"]==["recall","update_needs"]
    messages, tools = model.call_args_list[-2].args
    assert "自己办公，预算八千" in str(json.loads(messages[-1]["content"]))
    assert "resume_topic" not in str(tools)
    _,ctx = db.load(key,[BINDING])
    assert ctx.budget==6500 and ctx.requirements=={"purpose":"自己办公"}
