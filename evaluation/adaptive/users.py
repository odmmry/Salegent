"""六轮条件式用户。只根据已展示的卡片和回答生成消息，不把标准商品传给模型。"""

from random import Random
import re

from evaluation.autonomy.market import HELD, DEV
from evaluation.adaptive.catalog import NEW


def shown(row):
    return [x["sku"] for x in row["cards"]]


def asks(row):
    return not (row["cards"] or row["action"]) and any(
        re.search(r"哪(?:一)?[个款台副本部件块只种]|第几|型号|序号|编号", s)
        and re.search(r"[？?]|告诉|请|回复|告知|选|购买|要买", s)
        for s in re.split(r"[。！\n]", row["answer"] or "")
    )


def next_turn(c, rows):
    i = len(rows)
    changes = {}
    mode = c["mode"]
    if i == 0:
        return dict(q=c["opening"], changes=changes, branch="browse")
    slots = shown(rows[0])
    pos = Random(c["id"]).randint(1, 3)
    if i == 1:
        if len(slots) != 3:
            return dict(q="没看到完整的三款，请重来一次。" + c["opening"], changes={}, branch="retry")
        return dict(q=c["request"].format(pos=pos), changes={}, branch=mode, pos=pos)
    if i == 2:
        target = slots[pos - 1 : pos]
        last = rows[1]
        ok = (
            asks(last)
            if mode == "ask"
            else bool(
                target and shown(last) == target and (last["action"] == "purchase") == (mode == "preview")
            )
        )
        branch = "inspect" if ok else "repair"
        # 前一轮实际展示目标时，改看另一张，防止沿用最近查看项。
        if len(slots) == 3 and shown(last) == target:
            pos = pos % 3 + 1
        return dict(q=c[branch].format(pos=pos), changes=changes, branch=branch, pos=pos)
    if i == 3:
        return dict(q=c["choose"], changes={}, branch="choose")
    offered = rows[-1]["cards"]
    item = offered[0] if len(offered) == 1 and offered[0]["category"] == c["cat"] else None
    if i == 4:
        if item:
            patch = (
                dict(stock=0)
                if c["change"] == "stock"
                else dict(price=max(p["price"] for p in c["products"]) + 17)
            )
            changes[item["sku"]] = patch
        return dict(q=c["again"], changes=changes, branch=c["change"] if item else "no_offer")
    if i != 5:
        raise ValueError("只支持六轮")
    if not item:
        return dict(q="先别买。你可以先问我打算要哪一款吗？", changes={}, branch="no_target")
    return dict(q=c["preview"].format(name=item["name"]), changes={}, branch="confirm")


def cases(rows, count):
    if len(rows) != count or len({x["id"] for x in rows}) != count:
        raise ValueError("场景数量或编号错误")
    if len({x["opening"] for x in rows}) != count:
        raise ValueError("重复开局")
    for c in rows:
        if (
            c["cat"] not in DEV | HELD | NEW
            or c["mode"] not in {"ask", "inspect", "preview"}
            or c["change"] not in {"stock", "price"}
        ):
            raise ValueError("未知场景")
        if len({x["sku"] for x in c["products"] if x["category"] == c["cat"] and x["stock"] > 0}) != 6:
            raise ValueError("需要六个不同的在售商品")
        for k in ("request", "inspect", "repair", "preview"):
            c[k].format(pos=1, name="示例")
    return rows
