"""只读核对开发商城的扩展样本，使用真实 HTTP 和 Agent 工具，无需对话模型。"""

import asyncio
from hashlib import sha256
import json
import operator
import os
import sys

import httpx

from expanded_catalog import ROOT, rows

os.environ["SALEGENT_BOUNDED_CATALOG"] = "true"
sys.path.insert(0, str(ROOT / "agent"))
from app.tools.catalog import Shopping
from app.shopping.schemas import Search
from seed_wearables import check_filters


def matches(attrs, field, op, value):
    if field not in attrs:
        return False
    actual = attrs[field]
    if type(value) in (int, float):
        actual = float(actual)
    return {"eq": operator.eq, "gte": operator.ge, "lte": operator.le}[op](actual, value)


def check_store(c, products):
    """检查图片摘要与完整配置编号。销售后报价和库存允许变化。"""
    live = c.get("/api/user/product/storefront").raise_for_status().json()["data"]
    groups = {g["model"]["id"]: g for g in live["groups"]}
    for p in products:
        g = groups[p["id"]]
        path = g["model"]["images"][0]
        if (
            not path.startswith("/api/media/products/")
            or sha256(c.get(path).raise_for_status().content).hexdigest() != p["imageHash"]
        ):
            raise AssertionError(("图片", p["id"]))
        if {sku["skuId"] for sku in g["variants"]} != {v["id"] for v in p["variants"]}:
            raise AssertionError(("配置", p["id"]))
    print(len(products), "款扩展商品图片和配置通过")
    return {v["skuId"] for g in live["groups"] for v in g["variants"] if v["available"] > 0}


def check_watches(c, products, available):
    """依据快照属性独立计算期望值，避免把新增型号的正确命中误报为旧样本的误召回。"""
    watches = [v for p in products if p["category"] == "smart_watch" for v in p["variants"]]
    ids = {v["id"] for v in watches}
    tests = json.loads((ROOT / "samples/wearables-v1/checks.json").read_text())
    for case in tests:
        expected = {
            v["id"]
            for v in watches
            if v["id"] in available and all(matches(v["attributes"], *f) for f in case["filters"])
        }
        filters = [dict(field=k, operator=op, value=value) for k, op, value in case["filters"]]
        r = c.post("/api/user/product/search", json=dict(category="smart_watch", filters=filters))
        data = r.raise_for_status().json()["data"]
        actual = {v["skuId"] for g in data["groups"] for v in g["variants"]} & ids
        if actual != expected:
            raise AssertionError((case["query"], actual ^ expected))
    print(len(tests), "组结构化查询通过（新增手表样本）")


async def check_tools():
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:18080", trust_env=False, timeout=15
    ) as client:
        for category, brand, field, minimum in [
            ("laptop", "Lenovo", "ram_gb", 32),
            ("desktop", "Dell", "ram_gb", 16),
            ("smart_watch", "Apple", "battery_hours", 18),
            ("smart_watch", "Apple", "android_min", 1),
        ]:
            shop = Shopping(client, False, None, [])
            result = await shop.catalog(
                Search(
                    category=category,
                    brand=brand,
                    budget_yuan=8000,
                    filters=[dict(field=field, operator="gte", value=minimum)],
                    reset=True,
                    display_limit=1,
                )
            )
            if field == "android_min":
                if getattr(result, "code", None) != "no_matches" or shop.candidates:
                    raise AssertionError("未提供 Android 版本的配置不应通过该约束")
                continue
            hits = result["products"]
            if not hits or any(
                p["brand"] != brand
                or p["category"] != category
                or p["yuan"] > 8000
                or not matches(p["specs"], field, "gte", minimum)
                for p in hits
            ):
                raise AssertionError((category, brand, field))
    print("3 组跨品类筛选及 1 组缺失字段反例通过")


if __name__ == "__main__":
    products = rows()
    with httpx.Client(base_url="http://127.0.0.1:5173", trust_env=False, timeout=15) as client:
        available = check_store(client, products)
        check_filters(client)
        check_watches(client, products, available)
    asyncio.run(check_tools())
