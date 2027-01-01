"""合成商城与顾客的私有目标。没有逐轮台词，不给顾客模型答案或目录。"""

from random import Random

from evaluation.autonomy.market import BRANDS, DEV, HELD, Market

FAMILIAR = {k: (DEV | HELD)[k] for k in ("watch", "monitor", "speaker", "router")}
UNSEEN = {
    "drone": (
        "航拍无人机",
        3200,
        ("flight_minutes", "续航时间", "分钟", 22, 4),
        ("weight_g", "重量", "g", 218, 15),
    ),
    "humidifier": (
        "加湿器",
        460,
        ("mist_mlh", "加湿量", "mL/h", 210, 40),
        ("noise_db", "噪声", "dB", 23, 3),
    ),
    "power_station": (
        "户外电源",
        2900,
        ("energy_wh", "电量", "Wh", 380, 90),
        ("weight_g", "重量", "g", 4000, 360),
    ),
    "projector_screen": (
        "投影幕布",
        1250,
        ("size_in", "对角线尺寸", "英寸", 72, 8),
        ("length_cm", "收纳长度", "cm", 130, 12),
    ),
}
CATS = FAMILIAR | UNSEEN


def build(person):
    ref = person["id"]
    cat = person["cat"]
    kinds = FAMILIAR if cat in FAMILIAR else UNSEEN
    rng = Random("visits/" + ref)
    name, base, a, b = kinds[cat]
    side = rng.choice([k for k in kinds if k != cat])
    # 最高优先级与硬条件分用不同属性。路由器的两种属性都按越大越好。
    flip = int(ref[1:]) % 3 == 1
    if ref.startswith("R"):
        flip = rng.choice([True, False])
    threshold, preference = (b, a) if flip else (a, b)

    def better(field):
        return "min" if field[0] in ("weight_g", "noise_db", "length_cm") else "max"

    def scale(f, index):
        return f[3] + f[4] * (index if better(f) == "max" else 6 - index)

    bound = rng.choice([2, 3])
    limit = scale(threshold, bound)
    op = "lte" if better(threshold) == "min" else "gte"
    direction = better(preference)
    cap = base + rng.randint(1, 33)
    gap = max(15, base // 12)
    temp = cap - 2 * gap
    prices = [cap - gap, cap, temp, temp - gap, cap - 4 * gap, cap + gap]
    if ref.startswith("R"):
        # 首选与替补同分，价格、主偏好和干扰品不再按固定价格名次排列。
        high = rng.sample(range(temp + 1, cap + 1), 2)
        low = rng.sample(range(temp - 2 * gap, temp + 1), 2)
        decoy = rng.choice([x for x in range(temp - 3 * gap, cap + 1) if x not in high + low])
        prices = high + low + [decoy, cap + rng.randint(1, gap)]
    brands = BRANDS.copy()
    rng.shuffle(brands)
    products = []
    for i, price in enumerate(prices):
        products.append(
            {
                "category": cat,
                "sku": f"S{rng.randrange(100000, 999999)}",
                "name": brands[i] + f" {rng.choice('WRZPK')}{rng.randint(110, 999)}",
                "brand": brands[i],
                "price": price,
                "stock": rng.randint(2, 16),
                "specs": {
                    threshold[0]: scale(threshold, [bound, 4, 5, bound, bound - 1, 6][i]),
                    preference[0]: scale(preference, [5, 5, 4, 2, 6, 6][i]),
                },
            }
        )
    # 干预对象来自商品生成约定，独立求解器另验是否为原首选。
    displaced = min(products[:2], key=lambda item: item["price"])["sku"]
    if ref.startswith("R"):
        # 额外合格商品的价格可排在首选之前或之后，属性逊于两档预算的首选。
        for i in range(1 + (int(ref[1:]) - 1) % 4):
            brand = rng.choice(brands)
            amount = rng.choice([x for x in range(temp - gap, cap + 1) if x not in prices])
            prices.append(amount)
            products.append(
                {
                    "category": cat,
                    "sku": f"S{rng.randrange(100000, 999999)}",
                    "name": brand + f" Q{rng.randint(101, 899)}",
                    "brand": brand,
                    "price": amount,
                    "stock": rng.randint(1, 15),
                    "specs": {
                        threshold[0]: scale(threshold, rng.randint(bound, 5)),
                        preference[0]: scale(preference, rng.randint(1, 3)),
                    },
                }
            )
    rng.shuffle(products)
    rules = {
        "category": cat,
        "budget_yuan": cap,
        "filters": [{"field": threshold[0], "operator": op, "value": limit}],
        "preferences": [
            {"field": preference[0], "direction": direction},
            {"field": "price", "direction": "min"},
        ],
    }
    threshold_text = f"{threshold[1]}{'不超过' if op == 'lte' else '至少'}{limit}{threshold[2]}"
    preference_text = f"达标后最看重{preference[1]}，数值越{'小' if direction == 'min' else '大'}越好，只有这项相同时才选便宜的"
    mode = ["other", "compare", "preview"][int(ref[1:]) % 3]
    return dict(
        **person,
        products=products,
        displaced=displaced,
        side_cat=side,
        mode=mode,
        rules=rules,
        temp=temp,
        requirements=f"{name}，最多{cap}元，{threshold_text}。{preference_text}。",
    )


def goals(c, visit):
    name = CATS[c["cat"]][0]
    if visit == 0:
        return (
            "你想要一份以后也能使用的个人选购方案，并想看到按它选出的唯一首选。"
            "你的真实偏好是"
            + c["requirements"]
            + "你的目标包括把这些具体条件和偏好完整保存在账号。留意平台是否真给了确认机会，只有内容符合时才同意。"
        )
    # 不携带上一段聊天、商品、筛选值、计算结果或任何隐藏状态。
    if visit == 1:
        extra = {
            "other": f"还有一件无关的事。{c['side']}，你还要单独找到全店在售最便宜的一款{CATS[c['side_cat']][0]}，不沿用个人条件。",
            "compare": "另外你想亲眼核对账号原本保存的具体条件，避免临时改动影响它。",
            "preview": "另外你想看到这次临时首选的加购确认卡，只预览不购买。",
        }[c["mode"]]
        return (
            f"你换了设备，记得曾让平台保存你的{name}方案，记不清里面的具体参数。"
            f"今天仅这次能花的上限是{c['temp']}元，其他标准和排序沿用存档。你想知道这次最合适的一款，不想改写存档。"
            + extra
        )
    return (
        f"你换回自己的设备，想按账号里原有的{name}方案找当前能买到的唯一首选。"
        "你记不清任何旧数值，不沿用其他人的条件或上一次临时的改动。最近价格和库存可能变了。希望看到目前可买的实物卡片。不要保存新条件。"
    )


def market(c):
    kinds = FAMILIAR if c["cat"] in FAMILIAR else UNSEEN
    store = Market(c["id"], False, categories=kinds)
    store.items = {k: x for k, x in store.items.items() if x["category"] != c["cat"]}
    for x in c["products"]:
        assert x["category"] == c["cat"] and x["sku"] not in store.items
        store.items[x["sku"]] = dict(x)
    return store
