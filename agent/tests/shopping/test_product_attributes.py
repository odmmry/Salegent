"""给出模型动作，覆盖工具协议、品类隔离、方案恢复与再次核验。SQL 另由 ProductEditIT 验证。"""
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from openai.types.chat import ChatCompletionMessage

from app.memory import saved_plan
from app.runtime.orchestration import run_agent_turn
from app.shopping.schemas import Needs, Purchase, Search
from app.tools.catalog import Shopping
from app.tools.orders import OrderTools

pytestmark = pytest.mark.anyio
PULSE = dict(field="heart_rate", operator="eq", value=True)
LIGHT = dict(field="weight_g", operator="lte", value=40)
SCHEMA = dict(id="smart_watch", label="智能手表", fields=[
    dict(key="weight_g", label="重量", dataType="INTEGER", unit="g", operators=["eq","lte","gte"]),
    dict(key="heart_rate", label="心率监测", dataType="BOOLEAN", unit="", operators=["eq"]),
    dict(key="waterproof", label="防水", dataType="ENUM", unit="", operators=["in","eq"], options=["5ATM","3ATM"])
])
GROUP = dict(model=dict(name="手表", id="W", category="smart_watch"), variants=[
    dict(skuId="W1", totalFen=88800, available=2, attributes=dict(weight_g="36",heart_rate="true"))])


def action(name, **args):
    return ChatCompletionMessage(role="assistant", tool_calls=[
        dict(id=name, type="function", function=dict(name=name,arguments=json.dumps(args)))])


@pytest.fixture
async def shop(monkeypatch):
    monkeypatch.setenv("SALEGENT_BOUNDED_CATALOG","true")
    def respond(request):
        if request.url.path.endswith("/schema"):
            return httpx.Response(200,json=dict(code=1,data=[SCHEMA,dict(id="laptop",label="笔记本",fields=[dict(key="ram_gb",label="内存",unit="GB",dataType="INTEGER",operators=["gte"])])]))
        if request.method=="POST":
            assert request.url.path=="/api/user/product/search"
            query = json.loads(request.content)
            assert query["category"]=="smart_watch"
            assert query["filters"]==[LIGHT,PULSE]
            # 预览前模拟同一 SKU 的心率属性已经更改。
            groups = [] if query.get("ids") else [GROUP]
        else:
            assert request.url.path.endswith("/candidates") and request.url.params["ids"]=="W1"
            groups = [GROUP]
        return httpx.Response(200,json=dict(code=1,data=dict(groups=groups,categories=[SCHEMA])))
    async with httpx.AsyncClient(base_url="http://test",transport=httpx.MockTransport(respond)) as client:
        yield Shopping(client,False,None,[])


async def test_inspect_without_page_or_cards_returns_recoverable_feedback(shop):
    before = shop.needs()
    result = await shop.catalog(Search(inspect_only=True, display_limit=1))
    assert result.code == "no_selection"
    assert "search_support" in result.facts["guidance"]
    assert shop.needs() == before


async def test_discover_search_display_and_recheck(shop):
    model = AsyncMock(side_effect=[
        action("get_product_schema",category="智能手表"),
        action("catalog",category="smart_watch",filters=[LIGHT,PULSE],display_limit=1),
        action("show_products",skus=["W1"],focus=["heart_rate"])])
    result = await run_agent_turn("推荐支持心率且不超过40克的手表", OrderTools(None), model, shopping=shop)
    assert result["tools"]==["get_product_schema","catalog","show_products"]
    assert "心率监测 支持" in result["answer"] and "重量 36g" in result["answer"]
    shop.recent = shop.context.recent.copy()
    assert (await shop.purchase(Purchase(position=1))).code=="requirement_mismatch"
    assert not shop.context.previews


async def test_change_one_field_and_restore(shop):
    await shop.update_needs(Needs(category="智能手表",filters=[LIGHT,PULSE]))
    saved = saved_plan.extract(shop.context)
    assert saved["category"]=="smart_watch" and saved["filters"]==[LIGHT,PULSE]
    update = [dict(LIGHT,operator="gte",value=30),dict(LIGHT,value=38)]
    await shop.update_needs(Needs(filters=update))
    assert shop.needs()["filters"]==[PULSE,*update]
    await shop.update_needs(Needs(remove_filters=["weight_g"]))
    assert shop.needs()["filters"]==[PULSE]
    await shop.update_needs(Needs(category="laptop",filters=[dict(field="ram_gb",operator="gte",value=16)]))
    assert shop.needs()==dict(category="laptop",filters=[dict(field="ram_gb",operator="gte",value=16)])
    await shop.update_needs(Needs(category="smart_watch"))
    assert shop.needs()==dict(category="smart_watch")
    saved_plan.restore(shop.context,saved)
    assert (await shop.catalog(Search(display_limit=1)))["products"][0]["sku"]=="W1"


@pytest.mark.parametrize("bad",[
    dict(PULSE,value="true"),dict(PULSE,operator="lte"),dict(PULSE,field="ram_gb"),
    dict(LIGHT,value=False),dict(LIGHT,value=36.5),dict(field="waterproof",operator="in",value=["10ATM"])])
async def test_invalid_never_overwrites_context(shop,bad):
    await shop.update_needs(Needs(category="smart_watch",filters=[PULSE]))
    result=await shop.update_needs(Needs(filters=[bad],budget_yuan=10))
    assert result.code=="invalid_filters"
    assert shop.needs()==dict(category="smart_watch",filters=[PULSE])


async def test_failed_search_cannot_drop_a_constraint(shop):
    await shop.update_needs(Needs(category="smart_watch",filters=[PULSE]))
    shop.failed_constraints=shop.needs()
    assert (await shop.update_needs(Needs(remove_filters=["heart_rate"]))).code=="needs_permission"
    assert shop.needs()["filters"]==[PULSE]


def test_dialogue_schema_has_no_category_specific_fields():
    from app.tools.memory import PlanSearch
    from app.memory.legacy_selection import LEGACY
    for tool in (Needs, Search, PlanSearch):
        definition = json.dumps(tool.model_json_schema())
        assert all(f'"{key}"' not in definition for key in LEGACY)


async def test_generic_range_relaxation_keeps_other_bound_and_requeries(monkeypatch):
    """只给目录增加一个未在工具中声明过的品类，同时覆盖小数、范围、缺失、库存和确认。"""
    from app.shopping import filters
    monkeypatch.setenv("SALEGENT_BOUNDED_CATALOG","true")
    schema = dict(id="bottle",label="水杯",fields=[
        dict(key="volume",label="容量",dataType="NUMBER",unit="mL",operators=["gte","lte"]),
        dict(key="sealed",label="密封",dataType="BOOLEAN",unit="",operators=["eq"])])
    lower = dict(field="volume",operator="gte",value=450)
    upper = dict(field="volume",operator="lte",value=500)
    sealed = dict(field="sealed",operator="eq",value=True)
    def variant(sku, volume, available=1, sealed="true"):
        return dict(skuId=sku, totalFen=10000, available=available,
                    attributes=dict(volume=volume,sealed=sealed))
    requests = []
    def respond(request):
        if request.url.path.endswith("/schema"):
            return httpx.Response(200,json=dict(code=1,data=[schema]))
        query = json.loads(request.content)
        requests.append(query)
        if len(requests)==1:
            variants = []
        elif len(requests)==2:
            variants = [variant("small",440.5),variant("big",530),variant("out",449,0),
                        variant("missing",None),variant("other",449,1,"false")]
        else:
            variants = [variant("small",440.5)]
        group = dict(model=dict(id="B",category="bottle",name="水杯"),variants=variants)
        return httpx.Response(200,json=dict(code=1,data=dict(groups=[group],categories=[schema])))
    async with httpx.AsyncClient(base_url="http://test",transport=httpx.MockTransport(respond)) as client:
        shop = Shopping(client,False,None,[])
        initial = [lower,upper,sealed]
        result = await shop.catalog(Search(category="bottle",filters=initial,budget_yuan=100,display_limit=1))
        assert result.code=="no_matches" and not shop.candidates
        assert requests==[dict(category="bottle",filters=initial,budgetFen=10000),dict(category="bottle",filters=[sealed])]
        assert shop.context.requirements["filters"]==initial
        choices = filters.offer(shop.context,shop.adjustments,False)
        assert choices[0]["applied"]["filters"]==initial
        assert {row["value"] for row in choices}=={440.5,530}
        key = next(c["id"] for c in choices if c["operator"]=="gte")
        assert filters.apply(shop.context,key) and filters.apply(shop.context,key) is None
        assert choices[0]["applied"]["filters"]==initial
        next_shop = Shopping(client,False,None,[])
        next_shop.context = shop.context
        page = await next_shop.catalog(Search(display_limit=1))
        assert requests[-1]["filters"]==[dict(lower,value=440.5),upper,sealed]
        assert [p["sku"] for p in page["products"]]==["small"]


async def test_invalid_edit_is_atomic_and_new_type_clears_old_state(shop):
    await shop.update_needs(Needs(category="smart_watch",filters=[LIGHT,PULSE],budget_yuan=800))
    before = shop.needs()
    for args in (Needs(remove_filters=["typo"],budget_yuan=900),
                 Needs(filters=[LIGHT,dict(LIGHT,operator="gte",value=60)],budget_yuan=600),
                 Needs(priority="heart_rate",priority_quote="先保心率")):
        shop.question = "先保心率"
        assert (await shop.update_needs(args)).code=="invalid_filters"
        assert shop.needs()==before
    shop.context.cards = [dict(sku="unrelated")]
    shop.context.seen = ["watch"]
    await shop.update_needs(Needs(category="laptop"))
    assert shop.needs()==dict(category="laptop")
    assert not shop.context.seen and not shop.context.cards


async def test_old_sqlite_snapshot_migrates_once_and_old_button_expires(tmp_path):
    from app.session.store import ChatSessions
    from app.session.context import ChatContext
    from app.shopping.filters import current_options
    db = ChatSessions(tmp_path/"test.sqlite")
    legacy = ChatContext(category="laptop", budget=5000)
    legacy.requirements = dict(min_ram_gb=16, min_ssd_gb=1000, exclude_os="macOS", priority="min_ram_gb")
    legacy.adjustments = {"expires":9999999999,"rows":[dict(field="min_ram_gb",previous=16,value=8)]}
    key = db.commit(None,"guest:one",0,legacy,dict(question="旧对话"))
    revision,ctx = db.load(key,["guest:one"])
    assert not current_options(ctx)
    criteria = saved_plan.extract(ctx)
    assert criteria["priority"]=="ram_gb" and criteria["budget_yuan"]==5000
    assert criteria["filters"]==[dict(field="ram_gb",operator="gte",value=16),
                                 dict(field="ssd_label",operator="gte",value=1000),
                                 dict(field="os",operator="not_starts_with",value="macOS")]
    db.commit(key,"guest:one",revision,ctx,dict(question="续接"))
    assert saved_plan.extract(db.load(key,["guest:one"])[1])==criteria
