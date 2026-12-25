"""按页模拟真实目录。与一次性读取做对照，确保游标和型号分布不改变选购结果。"""
import json

import httpx
import pytest

from app.memory import saved_plan
from app.shopping.shortlist import CandidatePool
from app.shopping.schemas import Needs, Search
from app.tools.catalog import Shopping

SCHEMA = dict(id="camera", label="相机", fields=[
    dict(key="mass", dataType="NUMBER", label="机身重量", unit="g", operators=["lte","gte"]),
    dict(key="disk", dataType="CAPACITY", label="存储", unit="GB", operators=["gte"]),
    dict(key="finish", dataType="STRING", label="表面", unit="", operators=["eq"])])
LIGHT = dict(field="mass", direction="min")
LARGE = dict(field="disk", direction="max")
LIMIT = dict(field="mass", operator="lte", value=600)


def camera(i, **specs):
    return dict(sku=str(i), name="相机 X" if i<60 else f"型号{i}", yuan=2000+i,
                category="camera", specs=specs, stock=3)


def choose(items, step, preferences=(), question="推荐相机", compare=False):
    pool = CandidatePool(question, [], {"camera": SCHEMA}, preferences, diversity="none" if compare else "spu")
    for pos in range(0,len(items),step):
        page = items[pos:pos+step]
        pool.add({p["sku"]:p for p in page}, {p["sku"]:p["name"] for p in page})
    return pool.finish()


def test_late_winner_and_distinct_models_survive_arbitrary_page_boundaries():
    items = [camera(i,mass=300+i%17,disk="512GB") for i in range(3000)]
    items[-1] = camera(2999,mass=100,disk="1TB")
    for prefs in ([],[LIGHT],[LARGE,LIGHT]):
        rows, models = choose(items,128,prefs)
        assert len(rows)==len(set(models.values()))==24
        assert list(rows) == list(choose(items,len(items),prefs)[0])
        assert "2999" in rows
        if prefs:
            assert next(iter(rows))=="2999"


def test_preferences_rank_known_values_first_but_never_exclude_a_missing_value():
    items = [camera(63),camera(60,mass=400,disk="512GB"),camera(61,mass=400,disk="1.5TB"),
             camera(62,mass=350,disk="256GB")]
    assert list(choose(items,2,[LIGHT,LARGE])[0]) == ["62","61","60","63"]
    assert list(choose(items,3,[LARGE,LIGHT])[0]) == ["61","60","62","63"]
    assert list(choose(items,2,[dict(field="price",direction="min")])[0]) == ["60","61","62","63"]


def test_many_variants_do_not_crowd_out_models_unless_comparison_requested():
    items = [camera(i) for i in range(90)]
    for compare in (True, False):
        rows, models = choose(items, 7, question="对比相机 X 的配置",compare=compare)
        assert len(rows)==24
        assert list(models.values()).count("相机 X")== (24 if compare else 1)
    assert len(choose(items[:40],3)[0]) == 24


@pytest.mark.anyio
async def test_preferences_are_atomic_removable_and_bound_to_category():
    shop = Shopping(None,False,None,[])
    shop.attributes.schemas = {"camera":SCHEMA,"watch":dict(id="watch",label="手表",fields=[])}
    await shop.update_needs(Needs(category="camera",preferences=[LIGHT,LARGE],budget_yuan=3000))
    await shop.update_needs(Needs(budget_yuan=2600))
    before = shop.needs()
    assert before["preferences"]==[LIGHT,LARGE]
    for bad in ([LIGHT,LIGHT],[dict(LIGHT,field="finish")],[dict(LIGHT,field="unknown")]):
        feedback = await shop.update_needs(Needs(preferences=bad,budget_yuan=10000))
        assert feedback.code=="invalid_filters" and shop.needs()==before
    saved = saved_plan.extract(shop.context)
    await shop.update_needs(Needs(preferences=[]))
    assert "preferences" not in shop.needs()
    saved_plan.restore(shop.context, saved)
    assert shop.needs()==before
    await shop.update_needs(Needs(category="watch",budget_yuan=2600))
    assert shop.needs()==dict(category="watch",budget_yuan=2600)


@pytest.mark.anyio
@pytest.mark.parametrize("failure", [None,"repeat","disconnect"])
async def test_post_cursor_passes_filters_and_never_exposes_partial_results(monkeypatch,failure):
    monkeypatch.setenv("SALEGENT_BOUNDED_CATALOG","true")
    requests = []
    def respond(request):
        if request.url.path.endswith("schema"):
            return httpx.Response(200,json=dict(code=1,data=[SCHEMA]))
        body = json.loads(request.content)
        assert body["budgetFen"]==300000 and body["filters"]==[LIMIT] and "preferences" not in body
        requests.append(body.get("after"))
        n = len(requests)
        if failure=="disconnect" and n==2:
            return httpx.Response(503)
        variants = [dict(skuId=f"{n}-{i}",totalFen=290000,available=1,attributes={"mass":str(600-i)}) for i in range(128)]
        if n==5:
            variants[-1]["attributes"]["mass"]="101"
        groups = [dict(model=dict(id=str(n),name=f"型号{n}",category="camera"),variants=variants)]
        cursor = "1" if failure=="repeat" else str(n) if n<5 else None
        return httpx.Response(200,json=dict(code=1,data=dict(groups=groups,next=cursor,categories=[SCHEMA])))
    async with httpx.AsyncClient(base_url="http://test",transport=httpx.MockTransport(respond)) as client:
        shop = Shopping(client,False,None,[])
        result = await shop.catalog(Search(display_limit=1,category="camera",budget_yuan=3000,
                                           filters=[LIMIT],preferences=[LIGHT]))
    if failure:
        assert result.code=="store_unavailable" and not shop.candidates and len(requests)==2
    else:
        assert requests==[None,"1","2","3","4"]
        assert result["scope"]["matched"]==640 and len(result["products"])==24
        assert result["products"][0]["sku"]=="5-127"
