"""离线核对虚构样本与预期的一致性。无模型、数据库、网络或写操作。"""
import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def rows(name):
    with (ROOT / name).open(encoding="utf-8") as file:
        return list(csv.DictReader(file))


def total(offer):
    return int(offer["price_fen"]) + int(offer["shipping_fen"])


def inspect_sku(product, offer, evidence, hard):
    """同时保留可证实的冲突。缺失测试只代表未知，不能推断性能不达标。"""
    conflicts = []
    unknown = False
    if total(offer) > hard["max_total_fen"]:
        conflicts.append("price")
    if int(offer["available_qty"]) <= 0:
        conflicts.append("stock")
    if int(offer["eta_day"]) > hard["latest_day"]:
        conflicts.append("arrival")
    if product["form"] != hard["form"]:
        conflicts.append("form")

    compatible = [e for e in evidence if e["os"] == product["os"] and e["arch"] == product["arch"]]
    for kind, condition in [("software", "native"), ("plugin", hard["software"] + "-native")]:
        facts = {e["value"] for e in compatible if e["kind"] == kind
                 and e["subject"] == hard[kind] and e["condition"] == condition}
        if facts == {"unsupported"}:
            conflicts.append(kind)
        elif facts != {"supported"}:
            unknown = True

    fps = {int(e["value"]) for e in compatible if e["kind"] == "game"
           and e["subject"] == hard["game"] and e["condition"] == hard["condition"]
           and e["sku_id"] == product["sku_id"] and e["gpu_profile"] == product["gpu_profile"]
           and e["unit"] == "avg_fps"}
    if len(fps) != 1:
        unknown = True
    elif min(fps) < hard["min_avg_fps"]:
        conflicts.append("fps")
    return conflicts, unknown


def main():
    data = json.loads((ROOT / "cases.json").read_text(encoding="utf-8"))
    expected = json.loads((ROOT / "expected.json").read_text(encoding="utf-8"))
    products = rows("catalog.csv")
    offers = {o["sku_id"]: o for o in rows("offers.csv")}
    evidence = rows("evidence.csv")
    assert len(products) == len(offers) == 5
    assert len({e["id"] for e in evidence}) == len(evidence) == 9
    for item in evidence:
        file, anchor = item["source"].split("#")
        assert "\n## " + anchor.upper() + "\n" in (ROOT / file).read_text(encoding="utf-8")

    for case in data["cases"]:
        key = case["id"]
        target = expected[key]
        if not case["profile"]:
            assert target["next"] == "ask_requirements"
            print(key, "缺少课程约束，预期追问")
            continue
        hard = data["profiles"][case["profile"]]["hard"] | case.get("hard_patch", {})
        change = case.get("before_confirm", {})
        groups = {"eligible": [], "unknown": [], "conflicts": {}}
        for product in products:
            sku = product["sku_id"]
            offer = offers[sku].copy()
            if change.get("sku_id") == sku:
                offer.update(change)
            conflicts, unknown = inspect_sku(product, offer, evidence, hard)
            if conflicts:
                groups["conflicts"][sku] = conflicts
            else:
                groups["unknown" if unknown else "eligible"].append(sku)
        assert all(groups[k] == target[k] for k in groups), (key, groups)
        if change:
            old = case["pending"]
            assert old["id"] == target["invalidated"] and old["sku_id"] == change["sku_id"]
            assert change["quote_version"] > old["quote_version"]
            assert total(offers[groups["eligible"][0]]) - total(offers[old["sku_id"]]) == target["delta_fen"]
        print(key, groups)


if __name__ == "__main__":
    main()
