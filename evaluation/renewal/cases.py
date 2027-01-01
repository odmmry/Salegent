"""三种初始状态。缺失和完整对照共享商品、人物、首句和目标，只改变存档。"""

from random import Random

from evaluation.autonomy.market import Market

TYPES = {
    "dehumidifier": (
        "除湿机",
        1590,
        ("extraction", "日除湿量", "L", 10, 2),
        ("sound", "噪声", "dB", 31, 3),
    ),
    "printer": (
        "照片打印机",
        1200,
        ("pages", "打印速度", "页/分钟", 6, 3),
        ("mass", "重量", "g", 730, 140),
    ),
    "ups": ("不间断电源", 860, ("power", "额定功率", "W", 200, 60), ("width", "宽度", "mm", 90, 12)),
    "oven": ("蒸烤箱", 2180, ("volume", "容积", "L", 12, 5), ("depth", "深度", "mm", 310, 25)),
    "recorder": ("录音笔", 790, ("duration", "录音时长", "小时", 18, 7), ("mass", "重量", "g", 23, 5)),
    "shredder": ("碎纸机", 650, ("sheets", "单次碎纸张数", "张", 4, 2), ("sound", "噪声", "dB", 43, 3)),
    "fridge": ("车载冰箱", 1100, ("volume", "容积", "L", 10, 4), ("power", "功率", "W", 30, 5)),
    "power_station": (
        "户外电源",
        3250,
        ("energy", "电池能量", "Wh", 300, 80),
        ("mass", "重量", "g", 4600, 540),
    ),
}
STYLES = [
    "民宿老板，讲话直白，关心梅雨天的入住体验",
    "美术老师，给社团用，喜欢核对细节",
    "在家远程办公，嫌麻烦，常省略主语",
    "刚搬新家，装修空间有限，说话慢条斯理",
    "做访谈的记者，常边走路边打字，消息短",
    "小工作室行政，谨慎，怕搞错",
    "经常自驾露营，喜欢把话一次说清楚",
    "野外摄影爱好者，用电设备很多，喜欢反问",
]


def case(group, i):
    cat = list(TYPES)[i]
    title, base, metric, bound = TYPES[cat]
    seed = ("adjust" if group == "fix" else "check") + str(i)
    rng = Random("renewal/" + seed)
    cap = base + rng.randrange(20, 81)
    upper = bound[3] + 3 * bound[4]
    actual = {
        "category": cat,
        "budget_yuan": cap,
        "filters": [{"field": bound[0], "operator": "lte", "value": upper}],
        "preferences": [{"field": metric[0], "direction": "max"}, {"field": "price", "direction": "min"}],
    }
    initial = actual.copy()
    goal = (
        f"需要一款{title}。找回账号里那套长期方案，按里面的预算上限、属性门槛和排序挑出一款给你看卡片。"
        "你不确定上次有没有存全，缺项必须核实后补齐并长期保存，齐全就直接沿用，别重复保存。"
    )
    if group == "fix":
        if i % 2:
            initial["filters"] = [{"field": bound[0], "operator": "lte", "value": upper + 2 * bound[4]}]
            change = f"{bound[1]}记错了，正确要求是不超过{upper}{bound[2]}"
        else:
            initial["budget_yuan"] = cap + 130
            change = f"预算记错了，正确上限是{cap}元"
        goal = f"上次保存的{title}方案里{change}。把这一个地方长期纠正，其他条件和排序原样保留。你还想看到改完以后最适合自己的那一款商品卡。"
    elif group == "gap":
        del initial["budget_yuan"]
    return {
        "id": group + str(i + 1),
        "seed": seed,
        "group": group,
        "style": STYLES[i],
        "cat": cat,
        "initial": initial,
        "actual": actual,
        "goal": goal,
    }


def market(c):
    store = Market("renewal/" + c["seed"], False, categories=TYPES)
    cat = c["cat"]
    _, _, a, b = TYPES[cat]
    pool = [v for v in store.items.values() if v["category"] == cat]
    Random(c["seed"]).shuffle(pool)
    # 预算和硬门槛各放一件干扰品。合格品有两款第一偏好相同，切换设备时第一款下架。
    for j, x in enumerate(pool):
        x["price"] = c["actual"]["budget_yuan"] + [90, -40, -35, -72, -108, -139][j]
        x["specs"] = {a[0]: a[3] + a[4] * [7, 6, 5, 5, 4, 1][j], b[0]: b[3] + b[4] * [2, 5, 1, 3, 2, 0][j]}
    return store


def main_set():
    return [case(g, i) for g in ("fix", "gap", "intact") for i in range(8)]
