"""同一静止的本地 Java 演示目录，比较多路候选池、逐页精排、独立全排序。只读，不使用模型。"""
import asyncio
from collections import Counter
from decimal import Decimal
from itertools import product
import json
import os
from pathlib import Path
import sys
import unicodedata

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "agent"))
from app.shopping.schemas import Search
from app.tools.catalog import Shopping

# 覆盖不同量纲、并列、缺失和方向。第二字段是明确要求的平局规则。
SCENARIOS = {
    "laptop": (8000, ("weight_g", "min"), ("ram_gb", "max"), ("ssd_label", "max")),
    "desktop": (10000, ("weight_g", "min"), ("ram_gb", "max"), ("ssd_label", "max")),
    "smart_watch": (2000, ("case_weight_g", "min"), ("typical_days", "max"), ("screen_size", "max")),
}
LABELS = {"weight_g": "重量", "ram_gb": "内存", "ssd_label": "硬盘容量", "case_weight_g": "表壳重量",
          "typical_days": "典型续航天数", "screen_size": "屏幕尺寸"}
MODES = {"spu": "不同型号", "brand": "不同品牌", "none": "配置可重复型号"}


def order_all(data, category, budget, field, direction, mode):
    """独立基准。直接读全量商城，按分和 Decimal 排序，不导入候选池的数值转换和分组方法。"""
    rows, count = [], 0
    for group in data["groups"]:
        model = group["model"]
        if model["category"] != category:
            continue
        for v in group["variants"]:
            sku, fen = v["skuId"], v["totalFen"]
            if v["available"] <= 0 or (budget is not None and fen > budget * 100):
                continue
            count += 1
            raw = v["attributes"].get(field)
            brand = " ".join(unicodedata.normalize("NFKC", model.get("brand") or "").casefold().split())
            key = {"spu": model["id"], "brand": brand, "none": sku}[mode]
            if not key or raw in (None, ""):
                continue
            if field == "ssd_label":
                assert raw.endswith(("GB", "TB")), raw
                value = Decimal(raw[:-2]) * (1000 if raw.endswith("TB") else 1)
            else:
                value = Decimal(str(raw))
            rows.append((value if direction == "min" else -value, fen, sku, key))
    return sorted(rows), count


def best(rows, allowed=None):
    picked = {}
    for value, fen, sku, key in rows:
        if allowed is None or sku in allowed:
            picked.setdefault(key, (value, fen, sku))
        if len(picked) == 3:
            break
    return list(picked.values())


async def snapshot(client):
    response = await client.get("/api/user/product/storefront")
    response.raise_for_status()
    data = response.json()["data"]
    assert data["groups"], "需要已导入数据的本地演示商城"
    return data


async def run(origin="http://127.0.0.1:18080"):
    os.environ["SALEGENT_BOUNDED_CATALOG"] = "true"
    totals = Counter()
    async with httpx.AsyncClient(base_url=origin, trust_env=False) as client:
        data = await snapshot(client)
        for category, (cap, *axes) in SCENARIOS.items():
            stats = Counter()
            for (field, direction), budget, mode in product(axes, [None, cap], MODES):
                quote = f"按{LABELS[field]}从{'小到大' if direction == 'min' else '大到小'}，相同按价格升序"
                question = (f"预算{budget}元，" if budget else "") + f"{MODES[mode]}，{quote}，给我前三款"
                rows, count = order_all(data, category, budget, field, direction, mode)
                expected = best(rows)
                assert expected, (category, field, budget)
                request = Search(category=category, budget_yuan=budget, display_limit=3, diversity=mode,
                                 preferences=[dict(field=field, direction=direction), dict(field="price", direction="min")])
                old, new = Shopping(client, False, None, []), Shopping(client, False, None, [])
                old.question = new.question = question
                baseline = await old.catalog(request)
                ranked = await new.catalog(request.model_copy(update={"rank_quote": quote}))
                assert isinstance(baseline, dict) and isinstance(ranked, dict), (baseline, ranked)
                scope = ranked["scope"]
                assert (scope["matched"], scope["comparable"]) == (count, len(rows))
                # 给旧池最有利的比较条件。假设选品完全正确，且同值同价不同 SKU 也算覆盖。
                possible = best(rows, set(old.candidates))
                covered = [r[:2] for r in possible] == [r[:2] for r in expected]
                stats["baseline_can_cover"] += covered
                if not covered:
                    print("候选缺失", category, question, "原池最优", possible, "全量基准", expected)
                actual = ranked["display"]["ranked_skus"]
                assert actual == [r[2] for r in expected], (question, actual, expected)
                stats["ranked_exact"] += 1
                stats["store_ranked"] += scope.get("strategy") == "store"
                stats["multi_page"] += scope["pages"] > 1
                stats["incomplete_fields"] += count > len(rows)
                stats["cases"] += 1
            print(category, dict(stats))
            totals.update(stats)
        assert await snapshot(client) == data, "测试期间目录发生变化，请用静止数据重测"
    print(json.dumps(dict(skus=sum(len(g["variants"]) for g in data["groups"]), **totals)))


if __name__ == "__main__":
    asyncio.run(run())
