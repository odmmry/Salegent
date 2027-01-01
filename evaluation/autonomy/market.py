"""离线商品服务。一次会话共享一个全目录，查询条件完全来自实际 HTTP 请求。"""

import json
import operator
from random import Random

import httpx

# 品类名、首轮预算、两个属性的代码、标签、单位与区分度。
DEV = {
    "watch": (
        "智能手表",
        900,
        ("battery_mah", "电池容量", "mAh", 230, 53),
        ("weight_g", "重量", "g", 28, 5),
    ),
    "monitor": (
        "显示器",
        1600,
        ("refresh_hz", "刷新率", "Hz", 90, 25),
        ("brightness_nit", "亮度", "nit", 270, 40),
    ),
    "headset": (
        "头戴耳机",
        550,
        ("battery_mah", "电池容量", "mAh", 350, 74),
        ("weight_g", "重量", "g", 175, 18),
    ),
    "power_bank": (
        "充电宝",
        280,
        ("capacity_mah", "标称容量", "mAh", 5000, 3500),
        ("weight_g", "重量", "g", 150, 44),
    ),
}
HELD = {
    "projector": (
        "投影仪",
        1800,
        ("brightness_lm", "亮度", "lm", 400, 135),
        ("weight_g", "重量", "g", 700, 120),
    ),
    "reader": (
        "电子书阅读器",
        650,
        ("battery_mah", "电池容量", "mAh", 1000, 225),
        ("weight_g", "重量", "g", 140, 17),
    ),
    "speaker": ("蓝牙音箱", 350, ("power_w", "功率", "W", 8, 6), ("weight_g", "重量", "g", 225, 95)),
    "router": (
        "路由器",
        300,
        ("ports", "网口数量", "个", 2, 1),
        ("speed_mbps", "无线速率", "Mbps", 800, 400),
    ),
}
OPS = {
    op: getattr(operator, op.replace("gte", "ge").replace("lte", "le"))
    for op in ["lt", "lte", "gt", "gte", "eq"]
}
BRANDS = ["栖山", "薄荷", "回声", "海风", "青池", "夕禾"]


def metadata(kinds):
    return [
        dict(
            id=k,
            label=label,
            brands=BRANDS,
            fields=[
                dict(key=key, label=label, unit=unit, dataType="NUMBER", operators=list(OPS), options=[])
                for key, label, unit, *_ in fields
            ],
        )
        for k, (label, _, *fields) in kinds.items()
    ]


def catalog(seed, kinds):
    rng = Random(seed)
    items = {}
    for cat, (_, p, *fields) in kinds.items():
        cols = {}
        for key, _, _, base, delta in fields:
            values = [base + delta * i + rng.randrange(max(1, delta // 2)) for i in range(6)]
            rng.shuffle(values)
            cols[key] = values
        for i, price in enumerate([p - 100, p - 50, p, p + 100, p + 200, p + 300]):
            sku = f"S{rng.randrange(100000, 999999)}"
            assert sku not in items
            items[sku] = dict(
                sku=sku,
                name=BRANDS[i] + f" {rng.choice('TXGR')}{rng.randrange(10, 99)}",
                brand=BRANDS[i],
                category=cat,
                price=price,
                stock=rng.randint(2, 18),
                specs={k: col[i] for k, col in cols.items()},
            )
    return items


def matches(x, query):
    if query.get("ids") and x["sku"] not in query["ids"]:
        return False
    if not query.get("ids") and x["stock"] <= 0:
        return False
    if any(query.get(k) and query[k] != x[k] for k in ("category", "brand")):
        return False
    if query.get("budgetFen") is not None and x["price"] * 100 > int(query["budgetFen"]):
        return False
    return all(
        r["field"] in x["specs"] and OPS[r["operator"]](x["specs"][r["field"]], r["value"])
        for r in query.get("filters", [])
    )


class Market:
    def __init__(self, seed, held, products=None, *, categories=None):
        self.seed = seed
        kinds = categories or (HELD if held else DEV)
        self.meta = metadata(kinds)
        self.items = catalog(seed, kinds)
        if products:
            categories = {x["category"] for x in products}
            assert len(categories) == 1 and len(products) == 6 and categories <= kinds.keys()
            self.items = {k: v for k, v in self.items.items() if v["category"] not in categories}
            for x in products:
                assert x["sku"] not in self.items
                self.items[x["sku"]] = dict(x)
        self.reads = []
        self.turn = 0

    def start(self, i, changes):
        self.turn = i
        self.reads = []
        for sku, patch in changes.items():
            assert set(patch) <= {"stock", "price"}
            self.items[sku].update(patch)

    def serve(self, req):
        key = req.method, req.url.path.removeprefix("/api/user/product/")
        query = dict(req.url.params)
        if "ids" in query:
            query["ids"] = req.url.params.get_list("ids")
        if key == ("GET", "schema"):
            self.reads.append(["schema", {}])
            return httpx.Response(200, json=dict(code=1, data=self.meta))
        if key == ("POST", "search"):
            query = json.loads(req.content)
        elif key != ("GET", "candidates"):
            raise ValueError("禁止访问模拟目录以外的服务")
        if set(query) - {"ids", "filters", "category", "brand", "budgetFen"}:
            raise ValueError("不支持的查询")
        self.reads.append([key[1], query])
        items = [x for x in self.items.values() if matches(x, query)]
        Random(f"{self.seed}/{self.turn}").shuffle(items)
        groups = [
            dict(
                model=dict(name=x["name"], category=x["category"], brand=x["brand"]),
                variants=[
                    dict(
                        skuId=x["sku"],
                        attributes=x["specs"],
                        available=x["stock"],
                        totalFen=x["price"] * 100,
                    )
                ],
            )
            for x in items
        ]
        return httpx.Response(
            200,
            json=dict(
                code=1,
                data=dict(
                    groups=groups, categories=[dict(id=x["id"], label=x["label"]) for x in self.meta]
                ),
            ),
        )
