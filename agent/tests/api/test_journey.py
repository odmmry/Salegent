"""跨任务和跨账号验收。用有意传错的工具参数检查信任边界。"""
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from app.model.client import infer, tool_options
from openai import APIConnectionError, BadRequestError
from pydantic import ValidationError
from app.api import chat as chat_api
from app.memory import saved_plan
from app.shopping import reselection
from app.main import app
from app.session.store import ChatSessions, StaleSession
from app.session.context import ChatContext
from app.runtime.orchestration import run_agent_turn
from app.tools.catalog import Shopping
from app.shopping.schemas import Search, Purchase, Page
from app.tools.orders import OrderTools
from app.tools.refund_options import RefundOptions
from app.shopping.shortlist import shortlist
from tests.runtime.test_feedback import call, say, store

pytestmark = pytest.mark.anyio
OID = str(uuid4())
PLAN = "/api/user/agent/plan"
CHAT = "/api/user/agent/chat"


def original(unit=599900, quantity=1):
    return RefundOptions.model_validate(dict(orderId=OID, mode="RETURN", status="COMPLETED", wholeFen=0,
        items=[dict(skuId="mac", name="笔记本", specs="16GB", quantity=quantity,
                    unitFen=unit, returnable=quantity, processing=False)]))


def mock_orders():
    orders=AsyncMock(spec=OrderTools)
    orders.purchases.return_value = dict(orders=[dict(order_id=OID,status="COMPLETED",day="2026-12-01",name="电脑")])
    orders.refund_options.return_value=dict(options=original())
    return orders


async def test_action_amount_changes_and_replay():
    ctx=ChatContext(budget=9000, category="laptop")
    orders=mock_orders()
    draft=reselection.offer(ctx,original(),1000)
    assert ctx.budget==9000 and not ctx.excluded_skus
    action=reselection.Reprice(nonce=draft["nonce"],extra=1000)
    orders.refund_options.return_value=dict(options=original(599800))
    assert await reselection.convert(ctx, action,orders) is None
    assert ctx.budget==9000
    orders.refund_options.return_value=dict(options=original())
    label=await reselection.convert(ctx,action,orders)
    assert "6,999" in label and ctx.budget==6999 and ctx.excluded_skus==["mac"]
    assert await reselection.convert(ctx,action,orders) is None
    assert orders.refund_options.await_count==2


@pytest.mark.parametrize("invalid",[-1,1.5,True,"1000",1000001])
async def test_extra_must_be_confirmable_integer(invalid):
    with pytest.raises(ValidationError):
        reselection.Reprice(nonce="x"*18,extra=invalid)


async def test_missing_or_expired_basis():
    ctx=ChatContext()
    assert not reselection.offer(ctx,original(quantity=2),1000)
    draft=reselection.offer(ctx,original(),1000)
    ctx.offer["expires"]=0
    orders=mock_orders()
    assert await reselection.convert(ctx,reselection.Reprice(nonce=draft["nonce"],extra=10),orders) is None
    orders.refund_options.assert_not_awaited()


@pytest.mark.parametrize("count",[1,2])
async def test_history_ambiguity(count):
    orders=mock_orders()
    if count>1:
        orders.purchases.return_value["orders"].append(dict(order_id=str(uuid4()),status="DELIVERED",day="2026-12-02",name="电脑"))
    model=AsyncMock(side_effect=[call("find_purchases"),call("check_refund",order_id=OID,extra_yuan=1000)])
    result=await run_agent_turn("上次买的太慢，能退吗？想再加1000",orders,model,shopping=Shopping(None,True,None,[]))
    if count==1:
        assert result["budget_offer"]["extra"]==1000 and result["action"]=="refund"
    else:
        assert len(result["order_choices"])==2 and "budget_offer" not in result
        orders.refund_options.assert_not_awaited()


@pytest.mark.parametrize("status",["PENDING_PAYMENT","PAID","CLOSED","PAYMENT_VERIFYING","REFUNDED","SHIPPED"])
async def test_cancel_is_guarded_read_only(status):
    orders=mock_orders()
    orders.get_fulfillment.return_value=dict(order_id=OID,status=status)
    model=AsyncMock(return_value=call("review_cancel",order_id=OID))
    shop=Shopping(None,True,Page(kind="order",order_id=OID),[])
    r=await run_agent_turn("取消订单",orders,model,shopping=shop)
    assert ("cancel_target" in r)==(status=="PENDING_PAYMENT")
    assert len(orders.mock_calls)==1


async def test_restore_without_old_conversation_or_stale_checkout(tmp_path,monkeypatch):
    sessions=ChatSessions(tmp_path/"memory.db")
    ctx=ChatContext(budget=8000,category="laptop",requirements=dict(purpose="不得保存",min_ram_gb=16),
                    order_id=OID,excluded_skus=["mac"],previews=["old"])
    key=sessions.commit(None,"chat:old",0,ctx,{"question":"个人问题"})
    monkeypatch.setattr(chat_api,"sessions",sessions)
    identity=AsyncMock(return_value={"id":8,"username":"customer"})
    monkeypatch.setattr(chat_api,"verify_login",identity)
    monkeypatch.setattr(Shopping,"read",AsyncMock(return_value=store()))
    model=AsyncMock(side_effect=[call("catalog",display_limit=1),call("show_products",skus=["pc"])])
    async def ask(question,orders,context,shopping):
        assert not context.order_id and not context.previews and not context.history
        return await run_agent_turn(question,orders,model,context=context,shopping=shopping)
    monkeypatch.setattr(chat_api,"ask_model",ask)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://store") as client:
        assert (await client.post(PLAN,json={})).status_code==401
        client.cookies.set("SALEGENT_ACCESS","old")
        params=dict(operation="save",continuation=key,snapshot=chat_api.snapshot_id(saved_plan.extract(ctx)))
        assert (await client.post(PLAN,json=dict(params,snapshot="wrong"))).status_code==409
        stored=(await client.post(PLAN,json=params)).json()
        assert set(stored["conditions"])=={"category","budget_yuan","filters","excluded_skus"}
        assert (await client.post(PLAN,json=params)).status_code==409
        client.cookies.set("SALEGENT_ACCESS","new")
        version=stored["version"]
        assert (await client.post(PLAN,json={})).json()==stored
        identity.return_value={"id":9,"username":"other"}
        assert (await client.post(PLAN,json={})).json() is None
        restore=dict(question="沿用条件",plan_version=version)
        assert (await client.post(CHAT,json=restore)).status_code==412
        identity.return_value={"id":8,"username":"customer"}
        r=(await client.post(CHAT,json=restore)).json()
        assert r["products"][0]["sku"]=="pc"
        assert "macOS" not in str(model.call_args.args[0])
        assert (await client.post(PLAN,json=dict(operation="delete",version=version))).status_code==200
        assert (await client.post(CHAT,json=restore)).status_code==412


async def test_expiry(tmp_path,monkeypatch):
    sessions=ChatSessions(tmp_path/"plans")
    saved=saved_plan.update(sessions,"A",operation="save",conditions={"budget_yuan":3456})
    monkeypatch.setattr(saved_plan.time,"time",lambda:saved["expires"])
    assert not saved_plan.update(sessions,"A")
    with pytest.raises(StaleSession):
        saved_plan.update(sessions,"A",operation="delete",version=saved["version"])


async def test_joint_filter_and_recheck():
    shopping=Shopping(None,True,None,[])
    shopping.read=AsyncMock(return_value=store())
    req=Search.model_validate(dict(display_limit=1,software=dict(product="SOLIDWORKS",year=2026),
                                 also_required=[dict(product="Revit",year=2026)]))
    result=await shopping.catalog(req)
    assert list(shopping.candidates)==["pc"]
    assert [r["candidates"] for r in result["constraints"]]==[1,2]
    assert {x["product"] for x in shopping.evidence}=={"SOLIDWORKS","Revit"}
    shopping.recent=["old"]
    assert (await shopping.purchase(Purchase(position=1))).code=="software_no_match"
    assert not shopping.context.previews


async def test_confirmed_limit_cannot_be_raised_and_exclusion_persists():
    shopping=Shopping(None,True,None,[])
    shopping.context=ChatContext(budget=8000,excluded_skus=["pc"])
    shopping.locked_needs={"budget_yuan":8000}
    shopping.read=AsyncMock(return_value=store())
    for kw in [dict(clear=["budget_yuan"]),dict(budget_yuan=9000),dict(reset=True)]:
        assert (await shopping.catalog(Search(display_limit=1,**kw))).code=="needs_permission"
    await shopping.catalog(Search(display_limit=1))
    assert "pc" not in shopping.candidates and shopping.context.budget==8000


async def test_retry_scope():
    request=httpx.Request("POST","https://test.invalid")
    transient=APIConnectionError(request=request)
    fn=AsyncMock(side_effect=[transient,"ok"])
    assert await infer(fn, messages=["one"])=="ok"
    assert fn.call_count==2 and fn.call_args_list[0]==fn.call_args_list[1]
    invalid=BadRequestError("bad",response=httpx.Response(400,request=request),body=None)
    fn=AsyncMock(side_effect=invalid)
    with pytest.raises(BadRequestError):
        await infer(fn)
    assert fn.call_count==1


async def test_10000_candidates_preserve_named_product_and_limit():
    rows={str(i):dict(name=f"电脑{i}",category="laptop",specs=dict(weight_g=1200,ram_gb=16),yuan=i+100) for i in range(10000)}
    result=shortlist(rows, {s:s for s in rows}, "电脑8721 和其他便携产品对比", [])
    assert len(result)==24 and "8721" in result


async def test_original_quote_shown_only_when_price_changed():
    shop=Shopping(None,True,None,["pc"])
    shop.context=ChatContext(cards=[dict(sku="pc",name="pc",shown_fen=700000)])
    shop.read=AsyncMock(return_value=store())
    reply=await shop.purchase(Purchase(position=1))
    assert reply.reason=="preview" and "7,000" in reply.answer and "7,599" in reply.answer
    assert shop.change_note and shop.cards[0]["yuan"]==7599


async def test_stock_change_never_auto_substitutes_or_relaxes():
    ctx=ChatContext(recent=["pc"],budget=8000,category="laptop",cards=[dict(sku="pc",name="pc",shown_fen=730000)])
    shop=Shopping(None,True,None,ctx.recent)
    shop.read=AsyncMock(side_effect=[store(0),store()])
    model=AsyncMock(side_effect=[call("prepare_purchase",position=1),call("catalog",display_limit=1, alternatives=True),
                                 call("show_products",skus=["mac"])])
    result=await run_agent_turn("买刚才那款，缺货就看看其他型号",mock_orders(),model,context=ctx,shopping=shop)
    assert not result["action"] and not ctx.previews and ctx.budget==8000
    assert "299.00" in result["answer"] and "未自动替换" in result["answer"]
    assert all(t["function"]["name"]!="prepare_purchase" for t in model.call_args_list[1].args[1])


@pytest.mark.parametrize("q,count",[("换一款",1),("帮我选两台",2),("推荐3款",3),("第二款多少钱",None),
                                     ("我已有一台笔记本，推荐两款",2),("推荐两款或推荐三款",None)])
async def test_only_use_current_explicit_count(q,count):
    from app.shopping.schemas import requested_count
    assert requested_count(q)==count


async def test_missing_evidence_cannot_be_omitted():
    from tests.runtime.test_feedback import turn
    result,_=await turn(ChatContext(),"查这版的接口",call("catalog",display_limit=1,
        software=dict(product="AutoCAD",year=2025,feature="VBA")),say("可以去学校机房运行吗？"))
    assert "无法核实" in result["answer"] and "学校机房" in result["answer"]


async def test_single_inspection_survives_missing_structured_reply():
    from tests.runtime.test_feedback import turn
    r,_=await turn(ChatContext(recent=["pc"]),"这款库存还有12件对吧？",
                   call("catalog",display_limit=1,inspect_only=True), say("有12件。"),say("库存十二件。"))
    assert r["stop_reason"]=="answered" and not r["action"]
    assert r["products"][0]["sku"]=="pc" and "库存 6件" in r["answer"] and "12件" not in r["answer"]
    assert any(f["sku"]=="pc" and f["ref"]=="product_1.stock" for f in r["fact_refs"])


async def test_confirmed_action_has_scoped_tools_then_returns_to_normal():
    shop=Shopping(None,True,None,[])
    shop.confirmed_search=True
    shop.locked_needs={"budget_yuan":8000}
    shop.read=AsyncMock(return_value=store())
    ctx=ChatContext(budget=8000)
    model=AsyncMock(side_effect=[call("catalog",display_limit=1),call("show_products",skus=["pc"])])
    result=await run_agent_turn("继续选购",mock_orders(),model,context=ctx,shopping=shop)
    for invocation,name in zip(model.call_args_list,("catalog","show_products"),strict=True):
        tools=invocation.args[1]
        assert [tool["function"]["name"] for tool in tools]==[name]
        assert tool_options("deepseek-test", tools, confirmed_search=True)["tool_choice"]=="required"
    assert result["products"][0]["sku"]=="pc"
    model=AsyncMock(return_value=say("你好！"))
    await run_agent_turn("你好",mock_orders(),model,context=ctx,shopping=Shopping(None,True,None,ctx.recent))
    assert len(model.call_args.args[1])>2


async def test_card_repair_uses_existing_candidates_without_requery():
    shop = Shopping(None, True, None, [])
    shop.read = AsyncMock(return_value=store())
    model = AsyncMock(side_effect=[
        call("catalog", display_limit=1, distinct_models=True),
        say("建议拿这两台做对比"),
        call("show_products", skus=["pc", "mac"]),
    ])
    result = await run_agent_turn("对比两款不同型号", mock_orders(), model,
                                   context=ChatContext(), shopping=shop)
    repair_tools = model.call_args_list[2].args[1]
    assert [tool["function"]["name"] for tool in repair_tools] == ["show_products"]
    assert tool_options("deepseek-test", repair_tools)["tool_choice"] == "required"
    assert [p["sku"] for p in result["products"]] == ["pc", "mac"]
    shop.read.assert_awaited_once()
