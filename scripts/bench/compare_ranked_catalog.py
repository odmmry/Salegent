"""在同一只读实例交替调用旧分页和商城排序。计时包含品类发现，不含模型推理和基准 SQL。"""
import argparse
import asyncio
import json
import os
from statistics import median
from time import perf_counter
from unittest.mock import patch

import httpx

from check_ranked_100k import ROOT, Search, Shopping, instance, reference, sql, DB


async def trial(client, route, expected, count):
    traffic = []

    async def record(response):
        traffic.append((response.request.url.path.rsplit("/", 1)[-1], len(await response.aread())))

    client.event_hooks["response"] = [record]
    shop = Shopping(client, False, None, [])
    quote = "从轻到重，同重按价格从低到高"
    shop.question = "笔记本预算8000元，内存至少32GB，三个不同品牌，" + quote
    args = Search(category="laptop", budget_yuan=8000, display_limit=3, rank_quote=quote, diversity="brand",
                  filters=[dict(field="ram_gb", operator="gte", value=32)],
                  preferences=[dict(field="weight_g", direction="min"), dict(field="price", direction="min")])
    with patch.dict(os.environ, SALEGENT_CATALOG_RANKING="true" if route == "store" else "false"):
        start = perf_counter()
        response = await shop.catalog(args)
        ms = (perf_counter()-start)*1000
    assert isinstance(response, dict), response
    scope = response["scope"]
    assert scope.get("strategy", "pages") == route, scope
    assert count == scope["matched"] == scope["comparable"]
    assert list(shop.candidates) == response["display"]["ranked_skus"] == expected
    pages = 1 if route == "store" else (count+127)//128
    assert [n for n, _ in traffic] == ["schema"] + ["ranking" if route == "store" else "search"] * pages
    return dict(route=route, catalog_calls=pages, schema_calls=1, catalog_body_bytes=sum(b for _, b in traffic[1:]),
                schema_body_bytes=traffic[0][1], ms=round(ms, 2))


async def run():
    assert int(sql(f"SELECT COUNT(*) FROM {DB}.product_sku")) == 100000
    expected, count = reference(32, "brand")
    results = []
    async with httpx.AsyncClient(base_url="http://127.0.0.1:18182", trust_env=False) as client:
        for n in range(10):
            for route in (("pages", "store") if n%2 == 0 else ("store", "pages")):
                row = await trial(client, route, expected, count)
                if n >= 2:
                    results.append(dict(pair=n-1, **row))
    assert reference(32, "brand") == (expected, count)
    summary = {r: median(x["ms"] for x in results if x["route"] == r) for r in ("pages","store")}
    return dict(warmups_per_route=2, matched=count, top3=expected, median_ms=summary, samples=results)


def summarize(batches):
    for row in batches:
        assert (row["matched"], row["top3"]) == (batches[0]["matched"], batches[0]["top3"])
    results = [row for batch in batches for row in batch["samples"]]
    times = {route: [x["ms"] for x in results if x["route"] == route] for route in ("pages","store")}
    assert len(times["pages"]) == len(times["store"]) == 8 * len(batches)
    a, b = map(median, (times["pages"], times["store"]))
    return dict(dataset=DB, pairs=len(times["store"]), store_faster=sum(y<x for x,y in zip(times["pages"], times["store"])),
                median_ms=dict(pages=a, store=b), decrease_percent=round((1-b/a)*100, 2), batches=batches)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batches", type=int, default=3, choices=range(1, 11))
    args = parser.parse_args()
    os.chdir(ROOT)
    os.environ["SALEGENT_BOUNDED_CATALOG"] = "true"
    batches = []
    for _ in range(args.batches):
        with instance(18182, 4, True):
            batches.append(asyncio.run(run()))
    print(json.dumps(summarize(batches), indent=2))
