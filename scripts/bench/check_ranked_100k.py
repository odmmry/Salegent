"""在已有十万 SKU 隔离库上，对照 MySQL 窗口函数核对逐页排序。不会初始化或写入数据库。"""
import asyncio
from itertools import product
import json
import os
import sys

import httpx

from catalog_100k import DB, ROOT, sql
from compare_search import instance

sys.path.insert(0, str(ROOT / "agent"))
from app.shopping.schemas import Search
from app.tools.catalog import Shopping


def reference(ram, mode):
    partition = {"spu": "spu_id", "brand": "brand", "none": "sku_id"}[mode]
    # 测试库中的商品编号均为 ASCII，品牌为非空的规范中文名称。
    lines = sql(f"""USE {DB};
        WITH eligible AS (
            SELECT s.sku_id, p.spu_id, p.brand, q.price_fen+q.shipping_fen AS amount,
                   CAST(s.attributes->>'$.weight_g' AS UNSIGNED) AS mass
            FROM product_sku s JOIN product p USING(spu_id)
            JOIN inventory i USING(sku_id) JOIN sku_price q USING(sku_id)
            WHERE p.status=1 AND s.status=1 AND i.on_hand>i.reserved AND p.category_id='laptop'
              AND q.price_fen+q.shipping_fen<=800000
              AND CAST(s.attributes->>'$.ram_gb' AS UNSIGNED)>={ram}
        ), ranked AS (
            SELECT *, COUNT(*) OVER () AS total,
                   ROW_NUMBER() OVER (PARTITION BY {partition} ORDER BY mass,amount,CAST(sku_id AS BINARY)) AS pos
            FROM eligible WHERE mass>0
        ) SELECT sku_id,total FROM ranked WHERE pos=1 ORDER BY mass,amount,CAST(sku_id AS BINARY) LIMIT 3;""")
    result = [line.split() for line in lines.splitlines()]
    assert len(result) == 3
    return [row[0] for row in result], int(result[0][1])


async def run():
    assert int(sql(f"SELECT COUNT(*) FROM {DB}.product_sku")) == 100_000
    async with httpx.AsyncClient(base_url="http://127.0.0.1:18182", trust_env=False) as client:
        for ram, mode in product((32, 64), ("spu", "brand", "none")):
            expected, count = reference(ram, mode)
            shop = Shopping(client, False, None, [])
            group = {"spu": "三个不同型号", "brand": "三个不同品牌", "none": "三个配置，允许同一型号"}[mode]
            quote = "最轻的，重量相同选便宜的"
            shop.question = f"笔记本，8000元内，至少{ram}GB内存，给我{group}，{quote}"
            result = await shop.catalog(Search(
                display_limit=3, category="laptop", budget_yuan=8000, diversity=mode,
                filters=[dict(field="ram_gb", operator="gte", value=ram)], rank_quote=quote,
                preferences=[dict(field="weight_g", direction="min"), dict(field="price", direction="min")],
            ))
            assert isinstance(result, dict), result
            scope = result["scope"]
            assert count == scope["matched"] == scope["comparable"]
            actual = [item["sku"] for item in result["products"]]
            assert actual == expected, (ram, mode, actual, expected)
            print(json.dumps(dict(ram=ram, group=mode, matched=count, pages=scope["pages"], top3=actual)))


if __name__ == "__main__":
    os.chdir(ROOT)
    os.environ["SALEGENT_BOUNDED_CATALOG"] = "true"
    with instance(18182, 4, True):
        asyncio.run(run())
