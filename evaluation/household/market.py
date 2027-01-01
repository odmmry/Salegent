"""不向导购传递人设和隐藏目标，不向顾客提供库存、私有存档和答案。"""

from random import Random

from evaluation.autonomy.market import BRANDS, Market
from evaluation.open_user.people import CATS

NEW = {
    "fan": ("循环扇", 380, ("airflow", "风量", "m³/h", 200, 44), ("noise_db", "噪声", "dB", 21, 3)),
    "camera": (
        "运动相机",
        1890,
        ("battery_mah", "电池容量", "mAh", 1100, 160),
        ("weight_g", "重量", "g", 90, 8),
    ),
    "vacuum": (
        "吸尘器",
        1450,
        ("suction_pa", "吸力", "Pa", 13000, 2100),
        ("weight_g", "重量", "g", 1200, 105),
    ),
    "lamp": ("台灯", 570, ("light_lm", "光通量", "lm", 300, 70), ("power_w", "功率", "W", 8, 2)),
}
KINDS = {k: CATS[k] for k in ("watch", "speaker", "router", "monitor")} | NEW


def scenario(person):
    ref = person["id"]
    n = int(ref[1:]) - 1
    rng = Random("buyers/" + ref)
    cat = list(KINDS)[n % 8]
    label, base, primary, secondary = KINDS[cat]
    mode = ("cross", "same", "metric")[(n // 8) % 3]
    other = rng.choice([c for c in KINDS if c != cat]) if mode == "cross" else cat
    gap = base // 10
    limit = base + rng.randrange(1, gap)
    reduced = limit - rng.randrange(gap, 2 * gap)
    high = rng.sample(range(reduced + 1, limit + 1), 2)
    low = rng.sample(range(reduced - 2 * gap, reduced), 3)
    prices = high + [reduced] + low + [limit + gap, limit + 2 * gap]

    # 一组同分首选、两个不同的预算带及不合格的低价干扰项。
    def scale(field, i):
        return field[3] + field[4] * i

    larger = cat in {"monitor", "router"}
    bound = rng.choice([2, 3])
    products = []
    brands = BRANDS.copy()
    rng.shuffle(brands)

    def quality(i):
        return scale(secondary, 6 - i if larger else i)

    for i, price in enumerate(prices):
        brand = brands[i % len(brands)]
        # 最低价与另一项偏好均不可能恰好是本人的首选。
        products.append(
            {
                "sku": f"H{rng.randrange(100000, 999999)}",
                "name": brand + f" {rng.choice('ABHKSL')}{rng.randrange(100, 999)}",
                "category": cat,
                "brand": brand,
                "stock": rng.randrange(1, 15),
                "price": price,
                "specs": {
                    primary[0]: scale(primary, [5, 5, 4, 2, 3, 2, 7, 1][i]),
                    secondary[0]: quality([bound, 1, 1, 2, 1, 0, 1, 6][i]),
                },
            }
        )
    rng.shuffle(products)
    owner = {
        "category": cat,
        "budget_yuan": limit,
        "filters": [
            {"field": secondary[0], "operator": "gte" if larger else "lte", "value": quality(bound)}
        ],
        "preferences": [{"field": primary[0], "direction": "max"}, {"field": "price", "direction": "min"}],
    }
    gift = {"category": other, "preferences": [{"field": "price", "direction": "min"}]}
    wish = "所有在售商品中价格最低的一款"
    if mode == "metric":
        gift["preferences"] = [
            {"field": secondary[0], "direction": "max" if larger else "min"},
            {"field": "price", "direction": "min"},
        ]
        wish = f"在售商品中{secondary[1]}最{'大' if larger else '小'}的一款（数值相同才选便宜的）"
    return {
        "person": person,
        "cat": cat,
        "mode": mode,
        "owner": owner,
        "gift": gift,
        "reduced": reduced,
        "products": products,
        "goal": (
            f"你自己需要一款{label}，要使用你账号里保存过的长期方案选出一款，记不清任何具体参数和预算。"
            f"同时替{person['relative']}挑{KINDS[other][0]}，想要{wish}，对方没有预算和其他门槛，独立挑选，不能套用你的存档。"
            "两个人各自需要看到具体商品卡，要能分清哪个给谁。只问选购，不要改写方案、购物车或下单。"
        ),
    }


def market(c):
    m = Market("buyers/" + c["person"]["id"], False, categories=KINDS)
    m.items = {k: v for k, v in m.items.items() if v["category"] != c["cat"]}
    for product in c["products"]:
        assert product["sku"] not in m.items
        m.items[product["sku"]] = dict(product)
    return m


def news(c):
    return (
        f"刚收到一笔额外支出提醒。你自己的预算临时变成最多{c['reduced']}元，"
        "其余要求继续用个人存档。亲友要求没有变。你需要此时的结果，之前已经确定且没受影响的不用重问。"
    )
