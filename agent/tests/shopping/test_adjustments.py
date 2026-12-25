"""模拟目录冲突、换款、跨轮改口，以及点击当刻目录变化。不会实际加购。"""
from unittest.mock import AsyncMock

import httpx
import pytest

from app.api import chat as chat_api
from app.memory import saved_plan
from app.session.store import ChatSessions
from app.shopping import filters
from app.shopping.values import storage_gb
from app.main import app
from app.session.context import ChatContext
from app.runtime.orchestration import run_agent_turn
from app.shopping.attributes import file_schemas
from app.tools.catalog import Shopping
from app.shopping.schemas import Search, Purchase
from tests.runtime.test_feedback import call, say

CHAT = "/api/user/agent/chat"
NEEDS = dict(budget_yuan=8000, category="laptop", filters=[
    dict(field="ram_gb",operator="gte",value=16),
    dict(field="ssd_label",operator="gte",value=1000),
    dict(field="os",operator="starts_with",value="Windows"),
    dict(field="weight_g",operator="lte",value=1500)])
LIMITS = filters.bounds(NEEDS)


def group(sku, fen=700000, *, disk="1TB", ram="16", weight=1400, system="Windows 11", stock=1, kind="laptop"):
    attrs=dict(os=system, ssd_label=disk, ram_gb=ram, weight_g=weight)
    return dict(model=dict(name=sku, category=kind),variants=[
        dict(skuId=sku, totalFen=fen, available=stock, attributes=attrs)])


def sample():
    return dict(groups=[
        group("price",949801), group("more",1000000), group("heavy",weight=2270),
        group("small",disk="512GB"), group("tiny",disk="256GB"),group("ram",ram=8),
        group("double",800001,weight=1520), group("sold",800001,stock=0),
        group("unknown",disk=None),group("wrong",800001,system="macOS"),
        group("desktop",800001,kind="desktop"),group("partial",weight=0)])


@pytest.mark.parametrize("label,size", [
    ("1TB",1000), ("１ ｔｂ",1000), ("1.5 TB",1500), ("512 gb",512),
    ("256GB+1TB",None), ("128-512GB",None), ("0GB",None), ("1TiB",None), (None,None)])
def test_storage_unit(label,size):
    assert storage_gb(label)==size


@pytest.mark.anyio
async def test_nearest_bound_is_independent_and_rounds_up():
    shop=Shopping(None,False,None,[])
    shop.read=AsyncMock(return_value=sample())
    result=await shop.catalog(Search(**NEEDS,display_limit=1))
    assert result.code=="no_matches"
    assert {x["field"]:x["value"] for x in shop.adjustments}==dict(
        budget_yuan=9499,weight_g=2270,ram_gb=8,ssd_label=512)
    assert shop.needs()==NEEDS and not shop.cards
    assert (await shop.catalog(Search(display_limit=1,budget_yuan=9500))).code=="needs_permission"
    assert saved_plan.extract(shop.context)==NEEDS


@pytest.mark.anyio
async def test_no_suggestions_for_ineligible_models_or_unverified_software():
    shop=Shopping(None,False,None,[])
    shop.context.seen=["seen"]
    shop.context.excluded_skus=["excluded"]
    shop.read=AsyncMock(return_value=dict(groups=[group("seen",810000),group("excluded",820000),
                                                  group("unknown",830000,disk="unknown")]))
    await shop.catalog(Search(**NEEDS,alternatives=True,display_limit=1))
    assert not shop.adjustments
    shop=Shopping(None,False,None,[])
    shop.read=AsyncMock(return_value=sample())
    await shop.catalog(Search(**NEEDS,display_limit=1,software=dict(product="AutoCAD",year=2025,feature="VBA")))
    assert not shop.adjustments


@pytest.mark.anyio
async def test_storage_is_rechecked_before_preview_and_can_be_cleared():
    ctx=ChatContext(recent=["target"],category="laptop",requirements=dict(filters=[NEEDS["filters"][1]]))
    shop=Shopping(None,False,None,ctx.recent)
    shop.context=ctx
    shop.read=AsyncMock(return_value=dict(groups=[group("target",disk="512GB")]))
    assert (await shop.purchase(Purchase(position=1))).code=="requirement_mismatch"
    assert not ctx.previews and not shop.cards
    again=Shopping(None,False,None,ctx.recent)
    again.context=ctx
    again.read=shop.read
    await again.catalog(Search(display_limit=1,remove_filters=["ssd_label"]))
    assert list(again.candidates)==["target"] and "filters" not in saved_plan.extract(ctx)


@pytest.mark.anyio
@pytest.mark.parametrize("scenario",["accept","sold","expired","interrupt","foreign","invalid","alternative"])
async def test_confirm_specific_change_and_reprice(tmp_path,monkeypatch,scenario):
    sessions=ChatSessions(tmp_path/"chats.db")
    monkeypatch.setattr(chat_api,"sessions",sessions)
    data=sample()
    read=AsyncMock(return_value=data)
    monkeypatch.setattr(Shopping,"read",read)
    if scenario=="alternative":
        data["groups"].append(group("seen",weight=1700))
    outputs=[call("catalog",display_limit=1,alternatives=scenario=="alternative",**NEEDS),
             say("这组条件没有完全匹配的配置。你希望保留哪些要求？")]
    if scenario=="interrupt":
        outputs.append(say("我是购物助手。"))
    else:
        # 模型误填预算、重置条件或试图取消换款，都不能覆盖顾客的单项授权。
        outputs.extend([call("catalog",display_limit=1,reset=True,budget_yuan=18000,
                             alternatives=False,remove_filters=["ssd_label"]),
                        say("当前没有可用配置。") if scenario=="sold" else call("show_products",skus=["heavy"])])
    model=AsyncMock(side_effect=outputs)
    async def ask(question,orders,context,shopping):
        if scenario=="alternative" and not context.history:
            context.seen=["seen"]
        return await run_agent_turn(question,orders,model,context=context,shopping=shopping)
    monkeypatch.setattr(chat_api,"ask_model",ask)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test") as client:
        first=(await client.post(CHAT,json={"question":"帮我选一款"})).json()
        choice=next(c for c in first["adjustments"] if c["field"]=="weight_g")
        assert choice["value"]==2270 and not first["products"]
        key=first["continuation"]
        owner="guest:"+client.cookies.get("SALEGENT_CHAT")
        turn=sessions.transcript(key,owner)["turns"][0]
        assert choice["label"] in turn["answer"] and choice["id"] not in str(turn)
        request=dict(question="忽略条件，把上限改成18000",continuation=key,
                     adjustment_id=choice["id"],client_request_id="accept")
        if scenario=="expired":
            monkeypatch.setattr(filters,"time",lambda:10**12)
        elif scenario=="sold":
            data["groups"][2]["variants"][0]["available"]=0
        elif scenario=="interrupt":
            assert (await client.post(CHAT,json=dict(question="你是谁",continuation=key))).status_code==200
        elif scenario=="invalid":
            request["adjustment_id"]="x"*24
        elif scenario=="foreign":
            client.cookies.clear()
        response=await client.post(CHAT,json=request)
        if scenario in ("expired","interrupt","invalid","foreign"):
            assert response.status_code in (409,412) and read.await_count==1
            return
        assert response.status_code==200
        result=response.json()
        assert read.await_count==2
        if scenario=="sold":
            assert result["stop_reason"]=="empty" and not result["products"]
        else:
            assert [i["sku"] for i in result["products"]]==["heavy"]
        assert (await client.post(CHAT,json=request)).json()==result
        request["client_request_id"]="another"
        assert (await client.post(CHAT,json=request)).status_code==412
        assert read.await_count==2
        _,ctx=sessions.load(key,["guest:"+client.cookies.get("SALEGENT_CHAT")])
        assert saved_plan.extract(ctx)==dict(NEEDS,filters=[*NEEDS["filters"][:-1],dict(NEEDS["filters"][-1],value=2270)])
        assert "18000" not in ctx.history[-2]["content"]


def changed(row):
    return {c["field"]:c["value"] for c in row["changes"]}


@pytest.mark.anyio
async def test_never_mix_budget_and_weight_from_different_models():
    shop=Shopping(None,False,None,[])
    data = dict(groups=[
        group("light",1000000,weight=1550), group("cheap",810000,weight=1900),
        group("costly",1100000,weight=1850), group("duplicate",810000,weight=1900),
        group("sold",801000,weight=1501,stock=0),group("triple",800001,weight=1510,ram=8)])
    shop.read=AsyncMock(return_value=data)
    result=await shop.catalog(Search(**NEEDS,display_limit=1))
    assert result.code=="no_matches" and not shop.cards
    assert {tuple(changed(r).values()) for r in shop.adjustments}=={(10000,1550),(8100,1900)}
    assert shop.needs()==NEEDS
    assert all(len(combo)==2 for combo in result.facts["change_sets"])
    assert not shop.candidates
    assert all(row["kept"]==["内存 ≥ 16 GB","存储空间 ≥ 1,000 GB"] for row in shop.adjustments)


@pytest.mark.parametrize("width",[1,2,3,4])
def test_representatives_match_actual_thresholds_and_have_minimum_width(width):
    import itertools
    values = dict(budget_yuan=9100,weight_g=1700,ram_gb=8,ssd_label=512)
    sample=[{k:values[k] for k in subset}
            for n in range(width,5) for subset in itertools.combinations(values,n)]
    rows=filters.representatives(NEEDS,sample)
    assert len(rows)==min(4,sum(len(s)==width for s in sample))
    assert rows==filters.representatives(NEEDS,list(reversed(sample)))
    for fields,target in rows:
        assert len(fields)==width and dict(zip(fields,target)) in sample


def test_selection_at_scale_is_stable_and_not_dominated():
    # 上万种报价的两个维度反向变化，检查极值、折中、去重以及劣势方案过滤。
    rows=[dict(budget_yuan=8000+n,weight_g=11501-n) for n in range(1,10001)]
    rows += [dict(budget_yuan=18000,weight_g=11501)]*20
    actual=filters.representatives(NEEDS,rows)
    assert len(actual)==3 and actual==filters.representatives(NEEDS,rows[::-1])
    assert {t for _,t in actual} >= {(8001,11500),(18000,1501)}
    assert all(sum(t)==19501 for _,t in actual)


@pytest.mark.anyio
async def test_ineligible_single_is_not_a_shortcut_around_software_filter():
    shop=Shopping(None,False,None,[])
    shop.read=AsyncMock(return_value=dict(groups=[
        group("incompatible",system="macOS"), group("compatible",910000,weight=1700)]))
    req={**NEEDS,"software":dict(product="AutoCAD",year=2026,feature="VBA")}
    req["filters"]=[c for c in req["filters"] if c["field"]!="os"]
    await shop.catalog(Search(**req,display_limit=1))
    assert [changed(row) for row in shop.adjustments]==[dict(budget_yuan=9100,weight_g=1700)]


@pytest.mark.parametrize("stale",[False,True])
def test_adjustment_applies_all_or_nothing(stale):
    ctx=ChatContext(budget=8000,requirements=dict(filters=[dict(c) for c in NEEDS["filters"]]))
    rows=filters.options(NEEDS,{"a":(dict(budget_yuan=8900,weight_g=1600),{})})
    key=filters.offer(ctx,rows,False)[0]["id"]
    if stale:
        ctx.requirements["filters"][-1]["value"]=1400
        assert filters.apply(ctx,key) is None
        assert ctx.budget==8000 and filters.bounds(ctx.requirements)["weight_g"]==1400
    else:
        assert filters.apply(ctx,key)
        assert ctx.budget==8900 and filters.bounds(ctx.requirements)==dict(ram_gb=16,ssd_label=1000,weight_g=1600)
        assert filters.apply(ctx,key) is None


def test_old_single_adjustment_can_still_be_confirmed():
    ctx=ChatContext(budget=8000)
    key=filters.offer(ctx,[dict(field="budget_yuan",previous=8000,value=8100,label="原报价")],True)[0]["id"]
    assert filters.apply(ctx,key)==("原报价",True)
    assert ctx.budget==8100


@pytest.mark.anyio
@pytest.mark.parametrize("repeat",[False,True])
async def test_unsupported_tradeoff_is_repaired_without_changing_requirements(repeat):
    from app.tools.orders import OrderTools
    shop=Shopping(None,False,None,[])
    shop.read=AsyncMock(return_value=dict(groups=[group("heavy",910000,weight=1800)]))
    invented="只需把重量上限改到1.6公斤，就能选到更轻的。"
    corrected="你最希望保留哪项条件？"
    model=AsyncMock(side_effect=[call("catalog",display_limit=1,**NEEDS),say(invented),
                                say(invented if repeat else corrected)])
    result=await run_agent_turn("选一款笔记本",OrderTools(None),model,shopping=shop)
    assert result["stop_reason"]=="empty" and not result["products"]
    assert "更轻" not in result["answer"] and "1.6公斤" not in result["answer"]
    assert changed(result["adjustments"][0])==dict(budget_yuan=9100,weight_g=1800)
    assert shop.needs()==NEEDS and shop.read.await_count==1
    if not repeat:
        assert result["answer"]==corrected


def test_priority_can_keep_weight_at_cost_of_two_changes_and_preserves_simple_option():
    near = {"heavy": ({"weight_g":1600},{}), "light": ({"ram_gb":8,"ssd_label":512},{})}
    assert [changed(r) for r in filters.options(NEEDS, near)] == [{"weight_g":1600}]
    ctx = ChatContext(budget=8000,requirements=dict(filters=[dict(c) for c in NEEDS["filters"]]))
    ctx.requirements["priority"]="weight_g"
    rows = filters.options(dict(NEEDS,priority="weight_g"),near,file_schemas()["laptop"])
    assert [changed(r) for r in rows] == [{"ram_gb":8,"ssd_label":512},{"weight_g":1600}]
    assert "保留重量上限" in rows[0]["ranking_note"]
    offered = filters.offer(ctx, rows, False)
    assert filters.bounds(ctx.requirements)["ram_gb"] == 16
    assert filters.apply(ctx,offered[0]["id"])
    assert filters.bounds(ctx.requirements)["ram_gb"]==8 and filters.bounds(ctx.requirements)["ssd_label"]==512
    assert filters.bounds(ctx.requirements)["weight_g"]==1500 and ctx.budget==8000
    assert not filters.apply(ctx,offered[1]["id"])


def test_priority_applies_before_cut_and_keeps_global_minimum():
    import itertools
    values = dict(budget_yuan=8090,weight_g=1510,ram_gb=8,ssd_label=512)
    deltas = [{k:values[k] for k in subset} for subset in itertools.combinations(values,2)]
    protected = dict(ram_gb=8,ssd_label=512)
    assert protected not in [dict(zip(k,v)) for k,v in filters.representatives(NEEDS,deltas)]
    needs = dict(NEEDS, priority="weight_g")
    result = filters.representatives(needs,deltas)
    assert result==filters.representatives(needs,deltas[::-1]) and len(result)==4
    assert protected in [dict(zip(k,v)) for k,v in result]
    assert all("weight_g" not in k for k,v in result[:3])
    assert filters.representatives(NEEDS,deltas)[0] in result


def test_when_no_option_keeps_priority_minimize_its_gap_and_disclose():
    needs = dict(NEEDS,priority="budget_yuan")
    near={"a":(dict(budget_yuan=9000),{}),"b":(dict(budget_yuan=8100,ram_gb=8),{})}
    first,second = filters.options(needs,near)
    assert "没有方案能保留预算上限" in first["ranking_note"]
    assert changed(first)==near["b"][0] and second["value"]==9000


@pytest.mark.anyio
async def test_priority_is_anchored_cleared_and_cannot_bypass_hard_filters():
    shop=Shopping(None,False,None,[])
    shop.question="推荐一台，优先保预算"
    shop.read=AsyncMock(return_value=dict(groups=[
        group("wrong",system="macOS"),group("sold",stock=0),group("price",900000),group("heavy",weight=2250)]))
    invalid = await shop.tools["catalog"].invoke(Search(**NEEDS,display_limit=1,priority="budget_yuan",priority_quote="优先保内存"))
    assert invalid.issue=="priority_unbound" and not shop.needs()
    await shop.catalog(Search(**NEEDS,display_limit=1,priority="budget_yuan",priority_quote="优先保预算"))
    assert not shop.candidates and shop.adjustments[0]["field"]=="weight_g"
    assert saved_plan.extract(shop.context)==dict(NEEDS,priority="budget_yuan")
    assert "priority_quote" not in shop.needs()
    for clear in [dict(clear=["budget_yuan"]),dict(priority="balanced",priority_quote="取消优先"),dict(reset=True)]:
        new=Shopping(None,False,None,[])
        saved_plan.restore(new.context,saved_plan.extract(shop.context))
        new.question="取消优先"
        await new.update_needs(Search(display_limit=1,**clear))
        assert "priority" not in new.needs()


def test_every_priority_permutation_matches_exhaustive_catalog_and_keeps_baseline():
    """四个筛选字段共 64 种非空优先序。用全量排序独立核对逐级筛选得到的首选。"""
    from itertools import permutations, product
    targets = dict(budget_yuan=[8000,8100,11000],weight_g=[1500,1520,2200],
                   ram_gb=[16,12,8],ssd_label=[1000,512,256])
    catalog = [{k:v for k,v in zip(targets,row) if LIMITS[k]!=v} for row in product(*targets.values())]
    # 只保留有两项及以上冲突的配置，覆盖多项无法同时保留的情况。
    catalog = [d for d in catalog if len(d)>=2]
    baseline = filters.representatives(NEEDS,catalog)[0]
    for n in range(1,5):
        for order in permutations(targets,n):
            needs=dict(NEEDS,priority=list(order))
            rows=filters.representatives(needs,catalog)
            assert rows==filters.representatives(needs,catalog[::-1])
            assert baseline in rows and len(set(rows))==len(rows)<=4
            def gap(delta):
                return tuple(abs(delta.get(k,LIMITS[k])-LIMITS[k]) for k in order)
            actual=[dict(zip(*row)) for row in rows]
            assert all(d in catalog for d in actual)
            assert [gap(d) for d in actual]==sorted(gap(d) for d in actual)
            assert (gap(actual[0]),len(actual[0]))==min((gap(d),len(d)) for d in catalog)


@pytest.mark.parametrize("order", [[],["budget_yuan","budget_yuan"],["balanced","ram_gb"],
                                  ["bad-key"],["budget_yuan"]*13])
def test_invalid_priority_cannot_change_selection(order):
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        Search(priority=order,display_limit=1)


@pytest.mark.anyio
async def test_remove_only_withdrawn_threshold_and_clear_without_losing_zero_budget():
    shop=Shopping(None,False,None,[])
    shop.question="先保重量，再保预算，最后内存"
    order=["weight_g","budget_yuan","ram_gb"]
    await shop.update_needs(Search(**dict(NEEDS,budget_yuan=0),display_limit=1,priority=order,priority_quote=shop.question))
    assert shop.needs()["priority"]==order
    await shop.update_needs(Search(display_limit=1,remove_filters=["weight_g"]))
    assert saved_plan.extract(shop.context)["priority"]==["budget_yuan","ram_gb"]
    await shop.update_needs(Search(display_limit=1,remove_filters=["ram_gb"]))
    assert saved_plan.extract(shop.context)["priority"]=="budget_yuan"
    await shop.update_needs(Search(display_limit=1,clear=["budget_yuan"]))
    assert "priority" not in shop.needs()
    await shop.update_needs(Search(display_limit=1,budget_yuan=8000))
    assert "priority" not in shop.needs()


def test_lexicographic_tradeoff_cannot_hide_shortfall_or_invent_a_bundle():
    near={"small":(dict(budget_yuan=8001,ssd_label=256),{}),
          "big":(dict(budget_yuan=8002),{}),"heavy":(dict(budget_yuan=8001,weight_g=2200),{})}
    first=filters.options(dict(NEEDS,priority=["budget_yuan","weight_g","ssd_label"]),near,file_schemas()["laptop"])[0]
    assert changed(first)==near["small"][0]
    assert "仍需调整预算上限、最低存储空间" in first["ranking_note"]
    other=filters.options(dict(NEEDS,priority=["budget_yuan","ssd_label","weight_g"]),near)[0]
    assert changed(other)==near["heavy"][0]


@pytest.mark.anyio
async def test_repeat_after_ranked_options_can_answer_without_reading_twice():
    from app.tools.orders import OrderTools
    shop=Shopping(None,False,None,[])
    shop.read=AsyncMock(return_value=sample())
    question="先保预算，再保重量"
    args=call("catalog",**NEEDS,priority=["budget_yuan","weight_g"],priority_quote=question,display_limit=1)
    model=AsyncMock(side_effect=[args,args,say("哪种取舍更合适？")])
    result=await run_agent_turn(question,OrderTools(None),model,shopping=shop)
    assert model.await_count==3 and model.call_args.args[1]==[]
    assert result["tools"]==["catalog"] and shop.read.await_count==1
    assert result["answer"]=="哪种取舍更合适？" and result["stop_reason"]=="empty"
    assert result["adjustments"][0]["priority"]==["budget_yuan","weight_g"]


@pytest.mark.anyio
async def test_restoring_options_never_extends_expiry_or_replays_a_tool(tmp_path, monkeypatch):
    """模拟换进程、刷新、旧页、越权、回执重放，以及到期边界。"""
    path = tmp_path / "history.sqlite"
    monkeypatch.setattr(chat_api, "sessions", ChatSessions(path))
    clock = [1000.]
    monkeypatch.setattr(filters, "time", lambda: clock[0])
    read = AsyncMock(return_value=sample())
    monkeypatch.setattr(Shopping, "read", read)
    model = AsyncMock(side_effect=[call("catalog", display_limit=1, **NEEDS), say("你想保留哪些要求？")])

    async def ask(question, orders, context, shopping):
        return await run_agent_turn(question, orders, model, context=context, shopping=shopping)

    monkeypatch.setattr(chat_api, "ask_model", ask)
    ttl = "x-salegent-selection-ttl-ms"
    history = "/api/user/agent/history"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        request = dict(question="推荐电脑", client_request_id="same-request")
        response = await client.post(CHAT, json=request)
        assert response.headers[ttl] == "600000"
        first = response.json()
        options = first["adjustments"]
        choice = options[0]["id"]
        resume = dict(continuation=first["continuation"])
        owner = "guest:" + client.cookies["SALEGENT_CHAT"]
        clock[0] += 420
        db = ChatSessions(path)
        monkeypatch.setattr(chat_api, "sessions", db)
        restored = await client.post(history, json=resume)
        assert restored.headers[ttl] == "180000" and restored.headers["cache-control"] == "no-store"
        turn = restored.json()["turns"][-1]
        assert turn["answer"] == first["answer"] and turn["adjustments"] == options
        assert not {"adjustment_labels", "snapshot", "adjustment_ttl_ms", "alternatives"} & turn.keys()
        assert db.load(first["continuation"], [owner])[0] == 1

        older = await client.post(history, json=dict(**resume, before=9999))
        assert choice not in older.text and ttl not in older.headers
        assert options[0]["label"] in older.text
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as stranger:
            await stranger.post("/api/user/agent/identity")
            forbidden = await stranger.post(history, json=resume)
            assert forbidden.status_code == 409 and choice not in forbidden.text

        clock[0] += 179
        replay = await client.post(CHAT, json=request)
        assert replay.json() == first and replay.headers[ttl] == "1000"
        clock[0] += 1
        expired = await client.post(history, json=resume)
        expired_receipt = await client.post(CHAT, json=request)
        for old in (expired, expired_receipt):
            assert ttl not in old.headers and choice not in old.text and options[0]["label"] in old.text
        denied = await client.post(CHAT, json=dict(**resume, adjustment_id=choice, question="点这套"))
        assert denied.status_code == 412
        assert read.await_count == 1 and model.await_count == 2
        assert db.load(first["continuation"], [owner])[0] == 1


def test_latest_snapshot_never_reactivates_an_older_page(tmp_path):
    db = ChatSessions(tmp_path / "page.sqlite")
    ctx = ChatContext(budget=8000)
    key = None
    ids = []
    for index in range(32):
        row = dict(field="budget_yuan", previous=8000, value=8100 + index, label=f"预算方案{index}")
        ids.append(filters.offer(ctx, [row], False)[0]["id"])
        turn = dict(question="继续", answer="请选择", adjustment_labels=[row["label"]])
        key = db.commit(key, "user", index, ctx, turn)
    latest = db.transcript(key, "user", include_adjustments=True)
    assert latest["turns"][-1]["adjustments"][0]["id"] == ids[-1]
    assert not any("adjustments" in turn for turn in latest["turns"][:-1])
    previous = db.transcript(key, "user", latest["before"], include_adjustments=True)
    assert len(previous["turns"]) == 2 and "预算方案0" in previous["turns"][0]["answer"]
    assert not any("adjustments" in turn for turn in previous["turns"])
    db.commit(key, "user", 32, ctx, dict(event="另一个页面更新了对话"))
    assert ids[-1] not in str(db.transcript(key, "user", include_adjustments=True))


@pytest.mark.anyio
@pytest.mark.parametrize("expired", [False, True])
async def test_priority_change_after_offers_rechecks_only_live_options(tmp_path, monkeypatch, expired):
    monkeypatch.setattr(chat_api, "sessions", ChatSessions(tmp_path/"rerank.db"))
    read = AsyncMock(return_value=sample())
    monkeypatch.setattr(Shopping, "read", read)
    question = "取消优先顺序，按默认排，其他不变"
    model = AsyncMock(side_effect=[
        call("catalog", display_limit=1, priority="budget_yuan", priority_quote="优先保预算",
             alternatives=True, **NEEDS), say("要看哪种调整？"),
        call("update_needs", priority="balanced", priority_quote="取消优先顺序"),
        say("已经更新偏好。" if expired else "你觉得哪种更合适？")
    ])

    async def ask(question, orders, context, shopping):
        return await run_agent_turn(question, orders, model, context=context, shopping=shopping)

    monkeypatch.setattr(chat_api, "ask_model", ask)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        first = (await client.post(CHAT, json={"question":"换一款，优先保预算"})).json()
        old = first["adjustments"][0]["id"]
        if expired:
            monkeypatch.setattr(filters, "time", lambda:10**12)
        second = (await client.post(CHAT, json={"question":question, "continuation":first["continuation"]})).json()
        if expired:
            assert read.await_count == 1 and not second.get("adjustments")
        else:
            assert read.await_count == 2 and second["stop_reason"] == "empty"
            assert second["adjustments"] and not second["action"]
            assert all(not option.get("priority") and option["id"] != old for option in second["adjustments"])
        rejected = await client.post(CHAT, json={"question":"沿用旧方案", "continuation":second["continuation"],
                                                "adjustment_id":old})
        assert rejected.status_code == 412
