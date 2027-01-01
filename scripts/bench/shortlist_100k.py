"""用真实 Python 选品工具和只读 Java 商城检查候选裁剪。固定工具参数，不调用模型。"""
import asyncio
import json
import os
import sys
from time import perf_counter

import httpx

from catalog_100k import DB, ROOT, sql
from compare_search import instance

sys.path.insert(0, str(ROOT / "agent"))
from app.shopping.schemas import Search
from app.tools.catalog import Shopping


async def check(client, ram, brand=None):
    # 用独立 SQL 得到所有合格配置以及全局最小重量。并列时允许任一最轻型号排第一。
    brand_filter = {None: "", "云杉": "AND p.brand='云杉'"}[brand]
    expected = sql(f"""USE {DB};
        SELECT s.sku_id, s.attributes->>'$.weight_g' FROM product_sku s
        JOIN product p USING(spu_id) JOIN inventory i USING(sku_id) JOIN sku_price q USING(sku_id)
        WHERE p.status=1 AND s.status=1 AND i.on_hand>i.reserved AND p.category_id='laptop'
        AND q.price_fen+q.shipping_fen<=800000 AND CAST(s.attributes->>'$.ram_gb' AS UNSIGNED)>={ram}
        {brand_filter} ORDER BY s.sku_id;""")
    weights = {k:int(w) for k,w in (row.split() for row in expected.splitlines())}
    pages = []

    async def record(response):
        if response.request.url.path == "/api/user/product/search":
            data = await response.aread()
            pages.append(len(data))

    client.event_hooks["response"] = [record]
    shop = Shopping(client, False, None, [])
    request = Search(category="laptop", brand=brand, budget_yuan=8000,
                     filters=[dict(field="ram_gb", operator="gte", value=ram)],
                     preferences=[dict(field="weight_g", direction="min")], reset=True, display_limit=1)
    start = perf_counter()
    result = await shop.catalog(request)
    elapsed = perf_counter() - start
    if not isinstance(result, dict):
        raise RuntimeError(str(result))
    skus = [product["sku"] for product in result["products"]]
    assert result["scope"]["matched"] == len(weights)
    assert len(pages) == (len(weights)+127)//128
    assert len(skus) == len(set(skus)) == len(set(shop.models.values())) == 24
    assert set(skus) <= weights.keys()
    assert weights[skus[0]] == min(weights.values())
    ordered = list(weights)
    first_page_min = min(weights[k] for k in ordered[:128])
    if ram == 32 and brand is None:
        assert first_page_min > min(weights.values()), "该场景必须能区分只看首页与跨页取优"
    return dict(ram_gb=ram, brand=brand, matched=len(weights), pages=len(pages), returned=len(skus),
                models=len(set(shop.models.values())), first_sku=skus[0], min_weight_g=min(weights.values()),
                first_sku_page=ordered.index(skus[0])//128+1, first_page_min_g=first_page_min,
                page_bytes=sum(pages), tool_ms=round(elapsed*1000,2))


async def main():
    async with httpx.AsyncClient(base_url="http://127.0.0.1:18182", trust_env=False) as client:
        results = [await check(client,32), await check(client,64), await check(client,32,"云杉")]
        print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    os.chdir(ROOT)
    os.environ["SALEGENT_BOUNDED_CATALOG"] = "true"
    with instance(18182,4,True):
        asyncio.run(main())
