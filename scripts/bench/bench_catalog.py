"""通过 check-gateway 临时商城运行。对照完整目录与固定窗口的服务端 HTTP 开销。"""
from concurrent.futures import ThreadPoolExecutor
import json
from math import ceil
from pathlib import Path
from time import perf_counter
from urllib.request import urlopen
from urllib.parse import urlencode


def measure(database, sql, call, base):
    assert database.startswith("paytest_")
    sql(f"""USE {database};
    SET SESSION cte_max_recursion_depth=10001;
    INSERT INTO product_sku(sku_id,spu_id,attributes,sort_order)
    WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM seq WHERE n<10000)
    SELECT CONCAT('ZZ-',LPAD(n,5,'0')),spu_id,JSON_SET(attributes,'$.private_test','omit'),100+n
    FROM seq JOIN product_sku ON sku_id='SP-AIR13-1';
    INSERT INTO sku_price SELECT sku_id, 700000, 500, 1 FROM product_sku WHERE sku_id LIKE 'ZZ-%';
    INSERT INTO inventory SELECT sku_id,3,1 FROM product_sku WHERE sku_id LIKE 'ZZ-%';
    UPDATE product_sku SET status=0 WHERE sku_id='ZZ-00001';
    UPDATE inventory SET reserved=3 WHERE sku_id='ZZ-00002';
    """)
    path = "product/candidates"
    def variants(page):
        return [v for g in page["groups"] for v in g["variants"]]
    query, seen, pages = {},set(),0
    while True:
        page = call(path+"?"+urlencode(query))
        rows = variants(page)
        assert 0<len(rows)<=128
        pages+=1
        for row in rows:
            assert row["skuId"] not in seen and "private_test" not in row["attributes"]
            seen.add(row["skuId"])
        if not page.get("next"):
            break
        query["after"] = page["next"]
    assert {s for s in seen if s.startswith("ZZ-")} == {f"ZZ-{n:05}" for n in range(3,10001)}
    exact = variants(call(path+"?ids=ZZ-00001,ZZ-00002,ZZ-10000"))
    assert {v["skuId"]:v["available"] for v in exact} == {"ZZ-00002":0,"ZZ-10000":2}
    assert not variants(call(path+"?after=ZZ-00003&budgetFen=700499"))
    assert len(variants(call(path+"?after=ZZ-00003&budgetFen=700500&category=laptop")))==128
    def trial(endpoint):
        start=perf_counter()
        with urlopen(base+endpoint,timeout=45) as response:
            body=response.read()
        size=len(body)
        elapsed=perf_counter()-start
        assert json.loads(body)["code"]==1
        return elapsed*1000,size
    report = dict(synthetic=10000, available=len(seen), pages=pages, workers=4)
    for endpoint,n in [("product/storefront",96),(path,96),(path+"?ids=ZZ-10000",96)]:
        trial(endpoint)
        start=perf_counter()
        with ThreadPoolExecutor(4) as pool:
            items=list(pool.map(trial,[endpoint]*n))
        wall=perf_counter()-start
        ms=sorted(i[0] for i in items)
        report[endpoint]=dict(requests=n,bytes=items[0][1],p50_ms=round(ms[ceil(.5*n)-1],2),
                              p95_ms=round(ms[ceil(.95*n)-1],2),requests_per_second=round(n/wall,1))
        print(endpoint,report[endpoint])
    Path("docs/experiments/catalog-window.json").write_text(json.dumps(report,indent=2)+"\n")


def check_shortlist(database, sql, server):
    """一次性 MySQL 库。末页安排最轻的合格 SKU，以及更轻但超预算或无货的两款。"""
    import asyncio
    import os
    import httpx
    from app.shopping.schemas import Search
    from app.tools.catalog import Shopping

    assert database.startswith("paytest_")
    os.environ["SALEGENT_BOUNDED_CATALOG"] = "true"
    sql(f"""USE {database};
    SET SESSION cte_max_recursion_depth=10005;
    INSERT INTO product (spu_id,category_id,brand,name,images,sort_order)
    WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM seq WHERE n<100)
    SELECT CONCAT('BENCH-',n),'laptop','Mock',CONCAT('演示型号',n),images,100+n
    FROM seq JOIN product ON spu_id=(SELECT spu_id FROM product_sku WHERE sku_id='SP-AIR13-1');
    INSERT INTO product_sku(sku_id,spu_id,attributes,sort_order)
    WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM seq WHERE n<10002)
    SELECT CONCAT('ZZ-',LPAD(n,5,'0')),CONCAT('BENCH-',1+MOD(n,100)),
           JSON_SET(attributes,'$.weight_g',IF(n<10000,1600+MOD(n,300),10999-n),'$.ram_gb',128),n
    FROM seq JOIN product_sku ON sku_id='SP-AIR13-1';
    INSERT INTO sku_price SELECT sku_id,IF(sku_id='ZZ-10001',800000,700000),500,1
      FROM product_sku WHERE sku_id LIKE 'ZZ-%';
    INSERT INTO inventory SELECT sku_id,3,IF(sku_id='ZZ-10002',3,1)
      FROM product_sku WHERE sku_id LIKE 'ZZ-%';""")

    async def run():
        async with httpx.AsyncClient(base_url=server, trust_env=False) as client:
            shop = Shopping(client, False, None, [])
            for filters in ([dict(field="ram_gb", operator="gte", value=128)], None):
                start = perf_counter()
                result = await shop.catalog(Search(category="laptop", budget_yuan=8000, filters=filters,
                    preferences=[dict(field="weight_g", direction="min")], reset=True, display_limit=1))
                assert isinstance(result, dict), result
                scope = result["scope"]
                assert scope["matched"] >= 10000 and scope["returned"] == 24
                if filters:
                    assert scope["matched"] == 10000
                assert result["products"][0]["sku"] == "ZZ-10000"
                assert len(set(shop.models.values())) == 24
                assert not {"ZZ-10001", "ZZ-10002"}.intersection(shop.candidates)
                print("PASS", "属性筛选" if filters else "仅限预算", scope["matched"], "→ 24 个不同型号，首位 ZZ-10000",
                      round((perf_counter()-start)*1000), "ms")
    asyncio.run(run())
