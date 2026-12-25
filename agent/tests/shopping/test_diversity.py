"""选购时品牌限制和展示分组独立，历史配置复核不改原推荐顺序。"""
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import ValidationError

from app.memory import saved_plan
from app.shopping.shortlist import CandidatePool, brand_key
from app.shopping.schemas import Needs, Purchase, Search, Selection
from app.tools.catalog import Shopping


def test_group_before_truncation_across_pages():
    # 开头有五百种同品牌不同型号，只有最后一页包含其他品牌。
    rows = [dict(sku=str(i), brand="Same" if i<512 else str(i), category="camera",
                 name=f"型号{i}", specs={}, yuan=i+1) for i in range(541)]
    reference = None
    for step in (len(rows),128,7):
        pool = CandidatePool("",[],{},[dict(field="price",direction="min")],diversity="brand")
        for start in range(0,len(rows),step):
            batch = {row["sku"]:row for row in rows[start:start+step]}
            pool.add(batch, {k:v["name"] for k,v in batch.items()})
        selected, _ = pool.finish()
        # 低价优先和默认的高低价代表一起参与召回，切页不能改变最终名单。
        if reference is None:
            reference = list(selected)
        assert list(selected) == reference
        assert next(iter(selected)) == "0" and len(selected) == 24
        assert list(map(int, selected)) == sorted(map(int, selected))
        assert len({v["brand"] for v in selected.values()}) == 24


def test_old_recordings_replay_but_only_one_control_is_exposed():
    schema = Search.model_json_schema()["properties"]
    assert "diversity" in schema and "distinct_models" not in schema
    assert Search(display_limit=2,distinct_models=False).policy == "none"
    assert Search(display_limit=2,distinct_models=True).policy == "spu"
    assert Search(display_limit=3,inspect_only=True,diversity="brand").policy == "none"
    for bad in (dict(diversity="random"), dict(diversity="spu", distinct_models=True)):
        with pytest.raises(ValidationError):
            Search(display_limit=2,**bad)


@pytest.fixture
def shop(monkeypatch):
    monkeypatch.delenv("SALEGENT_BOUNDED_CATALOG",raising=False)
    shop = Shopping(None,False,None,[])
    groups = [dict(model=dict(id=spu,name=spu,brand=brand,category="laptop"),
                   variants=[dict(skuId=k,attributes={},available=1,totalFen=50000) for k in skus])
              for spu,brand,skus in [
                  ("A","Apple",["a1","a2","a3"]),("B","Apple",["b"]),
                  ("C","Apple",["c"]),("D","ASUS",["d"]),("E","HP",["e"]),
                  ("F"," ＡＰＰＬＥ ",["f"]),("G",None,["g"])]]
    shop.read = AsyncMock(return_value=dict(groups=groups))
    return shop


@pytest.mark.anyio
async def test_one_brand_then_variants_then_cross_brand(shop):
    data = await shop.catalog(Search(display_limit=3,category="laptop",brand=" apple ",diversity="spu"))
    assert data["display"]["diversity"]=="spu" and data["display"]["groups"]==3
    assert data["display"]["choose_one_per_group"] == [["a1","a2","a3"],["b"],["c"]]
    assert {v["brand"] for v in data["products"]}=={"Apple"}
    bad = await shop.select(Selection(skus=["a1","b","c"],focus=["unregistered"]))
    assert bad.facts["cause"]=="focus" and "brand" in bad.facts["focus_options"]
    output = await shop.select(Selection(skus=["a1","b","c"],focus=["brand","price"]))
    assert "品牌 Apple" in output.answer
    assert shop.context.recent==["a1","b","c"]
    assert saved_plan.extract(shop.context)==dict(category="laptop",brand="Apple")

    data = await shop.catalog(Search(display_limit=3,diversity="none"))
    assert data["applied"]["brand"]=="Apple"
    await shop.select(Selection(skus=["a3","a1","a2"]))
    assert shop.context.recent==["a3","a1","a2"]
    shop.recent = shop.context.recent.copy()
    assert (await shop.purchase(Purchase(position=2))).reason=="preview"
    assert shop.cards[0]["sku"]=="a1"
    before = shop.needs()
    conflict = await shop.catalog(Search(display_limit=3,diversity="brand",budget_yuan=555))
    assert conflict.code=="invalid_filters" and shop.needs()==before
    assert (await shop.update_needs(Needs(brand="unknown"))).code=="invalid_filters"
    assert shop.needs()==before

    data = await shop.catalog(Search(display_limit=3,diversity="brand",clear=["brand"]))
    assert data["display"]["groups"]==3
    assert "brand" not in data["applied"]
    for bad in (["a2","f","d"], ["g","d","e"]):
        assert (await shop.select(Selection(skus=bad))).code=="invalid_selection"
        assert shop.context.recent==["a3","a1","a2"]
    await shop.select(Selection(skus=["e","a2","d"]))
    assert [brand_key(c["brand"]) for c in shop.cards]==["hp","apple","asus"]
    assert shop.context.recent==["e","a2","d"]


@pytest.mark.anyio
async def test_group_shortage_does_not_invent_brands(shop):
    shop.read.return_value["groups"] = shop.read.return_value["groups"][:4]
    data = await shop.catalog(Search(display_limit=3, diversity="brand"))
    assert data["display"]["groups"]==2
    await shop.select(Selection(skus=["a1","b","d"]))
    assert shop.context.recent==["a1","d"]


@pytest.mark.anyio
async def test_brand_bound_to_search_relaxation_and_purchase(monkeypatch):
    monkeypatch.setenv("SALEGENT_BOUNDED_CATALOG","true")
    schema = dict(id="camera",label="相机",brands=["A","B"],fields=[
        dict(key="mass",dataType="NUMBER",operators=["lte"],unit="g",label="重量")])
    calls = []
    def respond(req):
        if req.url.path.endswith("/schema"):
            return httpx.Response(200,json=dict(code=1,data=[schema]))
        if req.method=="POST":
            body = json.loads(req.content)
            calls.append(body)
            assert body["brand"]=="A"
        data = dict(groups=[dict(model=dict(id=key,name=key,category="camera",brand=key),
                                 variants=[dict(skuId=key,attributes={"mass":mass},totalFen=100,available=1)])
                            for key,mass in [("A",500),("B",400)]],categories=[schema])
        return httpx.Response(200,json=dict(code=1,data=data))
    async with httpx.AsyncClient(base_url="http://test",transport=httpx.MockTransport(respond)) as client:
        s=Shopping(client,False,None,["B"])
        r=await s.catalog(Search(category="camera",brand="A",display_limit=1,
                                 filters=[dict(field="mass",operator="lte",value=350)]))
        assert r.code=="no_matches" and len(calls)==2
        assert s.adjustments[0]["changes"][0]["value"]==500
        s=Shopping(client,False,None,["B"])
        await s.update_needs(Needs(brand="A",category="camera"))
        assert (await s.purchase(Purchase(position=1))).code=="requirement_mismatch"
        assert not s.context.previews
