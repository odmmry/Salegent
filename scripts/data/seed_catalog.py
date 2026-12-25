"""为独立开发库生成首次导入 SQL。仅导入商品与报价，不读取内部成本文件。"""
import csv
import json
from pathlib import Path

DIRECTORY = Path(__file__).resolve().parents[2] / "samples/catalog-v1"


def read_rows(name):
    with (DIRECTORY / name).open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def literal(value):
    # 文本以 UTF-8 十六进制传递，避免引号、反斜杠或换行改变 SQL 含义。
    if isinstance(value, int):
        return str(value)
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False)
    return "CONVERT(X'" + value.encode().hex() + "' USING utf8mb4)"


def insert(table, columns, *values):
    print(f"INSERT INTO {table} ({columns}) VALUES ({', '.join(map(literal, values))});")


def main():
    store = json.loads((DIRECTORY / "store.json").read_text(encoding="utf-8"))
    products = read_rows("catalog.csv")
    offers = read_rows("offers.csv")
    if sorted(p["sku_id"] for p in products) != sorted(o["sku_id"] for o in offers):
        raise ValueError("配置与报价未一一对应")

    print("START TRANSACTION;")
    for key, template in store["templates"].items():
        insert("spec_template", "template_id,fields", key, template["fields"])
    for i, c in enumerate(store["categories"]):
        insert("category", "category_id,name,template_id,sort_order", c["id"], c["label"], c["template"], i)
    for i, m in enumerate(store["models"]):
        insert("product", "spu_id,category_id,brand,name,images,sort_order",
               m["id"], m["category"], m["brand"], m["name"], m["images"], i)
    for i, row in enumerate(products):
        sku, spu = row.pop("sku_id"), row.pop("spu_id")
        insert("product_sku", "sku_id,spu_id,attributes,sort_order", sku, spu, row, i)
    for row in offers:
        insert("sku_price", "sku_id,price_fen,shipping_fen,quote_version",
               row["sku_id"], int(row["price_fen"]), int(row["shipping_fen"]), int(row["quote_version"]))
        insert("inventory", "sku_id,on_hand,reserved",
               row["sku_id"], int(row["on_hand"]), int(row["reserved"]))
    print("COMMIT;")


if __name__ == "__main__":
    main()
