"""仅在测试中构造 120 款、960 个配置。固定模型动作，检查真实导购工具返回给模型的商品范围。"""
import json
from itertools import product
from unittest.mock import AsyncMock

import pytest

from app.shopping.shortlist import LIMIT
from app.runtime.orchestration import run_agent_turn
from app.tools.catalog import Shopping
from app.tools.orders import OrderTools
from tests.runtime.test_feedback import call, say


def sample_store():
    groups = []
    for i, (category, system, series) in enumerate(product(
            ("laptop", "desktop"), ("Windows 11", "macOS", "Linux"), range(20))):
        name = f"模拟机型{i:03}"
        variants = []
        for j, (ram, disk) in enumerate(product((8, 16, 32, 64), ("512GB", "1TB"))):
            attrs = dict(os=system, ram_gb=ram, ssd_label=disk, weight_g=1000+series*100)
            price = 279900 + series*25000 + j*50000
            variants.append(dict(skuId=f"TEST-{i:03}-{j}", totalFen=price, available=(i+j)%7,
                                 attributes=attrs))
        groups.append(dict(model=dict(name=name, category=category, id=f"T{i}"), variants=variants))
    return dict(groups=groups)


@pytest.mark.anyio
@pytest.mark.parametrize("category,system,budget,weight", [(*pair, *limits) for pair in product(
    ("laptop", "desktop"), ("Windows", "macOS", "Linux"))
    for limits in ((4999, 1600), (5299, 1800), (8000, 1800), (12000, 3000))])
async def test_catalog_candidate_window(monkeypatch, category, system, budget, weight):
    monkeypatch.delenv("SALEGENT_BOUNDED_CATALOG", raising=False)
    store = sample_store()
    eligible = {v["skuId"] for g in store["groups"] if g["model"]["category"] == category
                for v in g["variants"] if v["available"] > 0 and v["totalFen"] <= budget * 100
                and v["attributes"]["os"].startswith(system) and v["attributes"]["ram_gb"] >= 32
                and v["attributes"]["ssd_label"] == "1TB" and v["attributes"]["weight_g"] <= weight}
    shop = Shopping(None, False, None, [])
    shop.read = AsyncMock(return_value=store)
    question = f"推荐{system}的{category}，预算{budget}元，至少32GB内存、1TB硬盘，重量不超过{weight}克"
    async def choose(messages, tools):
        if messages[-1]["role"] == "user":
            return call("catalog", category=category, budget_yuan=budget, filters=[
                dict(field="os",operator="starts_with",value=system),
                dict(field="ram_gb",operator="gte",value=32),
                dict(field="ssd_label",operator="gte",value=1000),
                dict(field="weight_g",operator="lte",value=weight)], display_limit=1)
        rows = json.loads(messages[-1]["content"])["data"]["products"]
        return call("show_products", skus=[rows[0]["sku"]]) if rows else say("没有满足所有条件的配置。")

    model = AsyncMock(side_effect=choose)
    result = await run_agent_turn(question, OrderTools(None), model, shopping=shop)
    data = json.loads(model.await_args_list[1].args[0][-1]["content"])["data"]
    visible = {row["sku"] for row in data["products"]}
    assert visible <= eligible and len(visible) == min(len(eligible), LIMIT)
    if len(eligible) > LIMIT:
        assert data["scope"]["matched"] == len(eligible)
    cards = [p["sku"] for p in result["products"]]
    assert cards == ([data["products"][0]["sku"]] if eligible else [])
