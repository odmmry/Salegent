"""仅在项目本机 MySQL 追加 catalog-v2。默认校验，--trial 在一次性隔离库预演，--apply 写入日常库。"""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit
from urllib.request import urlopen
from uuid import uuid4, uuid5, NAMESPACE_URL

from seed_catalog import literal

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "samples/catalog-v2"
CACHE = ROOT / ".tools/catalog-images"
MYSQL = [str(ROOT / "scripts/mysql-local"), "sql", "-Ns"]
TABLES = (
    "category",
    "attribute_definition",
    "product_type_attribute",
    "catalog_generation",
    "product_image",
    "product",
    "product_sku",
    "sku_price",
    "inventory",
)
ALLOWED = {
    "psref.lenovo.com",
    "www.dell.com",
    "www.asus.com",
    "www.mi.com",
    "support.apple.com",
    "consumer.huawei.com",
    "i.dell.com",
    "dlcdnwebimgs.asus.com",
    "cdsassets.apple.com",
    "i01.appmifile.com",
    "i02.appmifile.com",
}


def query(sql):
    return subprocess.check_output(MYSQL, input=sql, text=True, cwd=ROOT).strip()


def rows():
    return [json.loads(line) for line in (DATA / "products.jsonl").read_text().splitlines()]


def photo(product, fetch):
    key = product["imageHash"]
    if not re.fullmatch("[0-9a-f]{64}", key):
        raise ValueError(key)
    path = CACHE / key
    if not path.exists() and fetch:
        with urlopen(product["image"], timeout=30) as f:
            data = f.read(2097153)
        if sha256(data).hexdigest() != key:
            raise ValueError("官网图片已更改，请重新核对 " + product["name"])
        CACHE.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    data = path.read_bytes()
    if len(data) > 2097152 or sha256(data).hexdigest() != key:
        raise ValueError(path)
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", data
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", data
    raise ValueError("不支持的图片 " + key)


def check(products, fetch):
    counts = Counter(p["category"] for p in products)
    if counts != {"laptop": 93, "desktop": 39, "smart_watch": 27}:
        raise ValueError(counts)
    ids = set()
    for p in products:
        for key in ("source", "image"):
            url = urlsplit(p[key])
            if url.scheme != "https" or url.hostname not in ALLOWED:
                raise ValueError(url.hostname)
        if p["id"] in ids or not re.fullmatch("EX-[A-F0-9]{10}", p["id"]):
            raise ValueError(p["id"])
        ids.add(p["id"])
        seen = set()
        for v in p["variants"]:
            a = v["attributes"]
            fields = (
                {"watch_finish"}
                if p["category"] == "smart_watch"
                else {"os", "cpu", "gpu", "ram_gb", "ssd_label", "weight_g"}
            )
            if not fields <= a.keys() or v["id"] in ids or v["fen"] <= 0 or v["stock"] <= 0:
                raise ValueError(v["id"])
            attrs = json.dumps(a, sort_keys=True)
            if attrs in seen or (p["brand"] == "Apple" and "android_min" in a):
                raise ValueError(v["id"])
            ids.add(v["id"])
            seen.add(attrs)
        photo(p, fetch)
    if len(ids) != 159 + 474:
        raise ValueError("商品数量异常")
    print("已校验 159 款、474 个配置和对应图片")


def values(*xs):
    return "(" + ",".join(literal(x) for x in xs) + ")"


def statements(products):
    # 未标明的参数保持空缺。无 Android 支持和没有给出最低系统版本均不填写虚假数字。
    yield "START TRANSACTION;"
    yield """UPDATE product_type_attribute SET is_required=0 WHERE type_id='smart_watch'
        AND attribute_code IN ('case_weight_g','screen_size','typical_days','aod_days','heart_rate',
        'strap_material','wrist_min_mm','wrist_max_mm','android_min','ios_min');"""
    yield """INSERT INTO attribute_definition VALUES
       ('pairing','配对平台','STRING','',JSON_ARRAY()),
       ('battery_hours','标称续航可达','INTEGER','小时',JSON_ARRAY()),
       ('spec_basis','配置来源','STRING','',JSON_ARRAY()),
       ('weight_note','重量说明','STRING','',JSON_ARRAY());"""
    yield """INSERT INTO product_type_attribute VALUES
       ('smart_watch','pairing',0,1,12),('smart_watch','battery_hours',0,1,13),
       ('smart_watch','spec_basis',0,0,130),('desktop','spec_basis',0,0,130),
       ('laptop','spec_basis',0,0,130),('desktop','weight_note',0,0,120),('laptop','weight_note',0,0,120);"""
    for n, p in enumerate(products):
        image = str(uuid5(NAMESPACE_URL, p["id"] + p["imageHash"]))
        mime, data = photo(p, False)
        yield f"INSERT INTO product_image(image_id,mime_type,content) VALUES ('{image}','{mime}',X'{data.hex()}');"
        yield (
            "INSERT INTO product(spu_id,category_id,brand,name,images,sort_order) VALUES "
            + values(
                p["id"],
                p["category"],
                p["brand"],
                p["name"],
                ["/api/media/products/" + image],
                10100 + n,
            )
            + ";"
        )
        for i, v in enumerate(p["variants"]):
            attrs = dict(
                v["attributes"], form=p["category"], family=p["name"], evidence_level=p["basis"]
            )
            yield (
                "INSERT INTO product_sku(sku_id,spu_id,attributes,sort_order) VALUES "
                + values(v["id"], p["id"], attrs, i)
                + ";"
            )
            yield (
                "INSERT INTO sku_price(sku_id,price_fen,shipping_fen,quote_version) VALUES "
                + values(v["id"], v["fen"], 0, 1)
                + ";"
            )
            yield (
                "INSERT INTO inventory(sku_id,on_hand,reserved) VALUES "
                + values(v["id"], v["stock"], 0)
                + ";"
            )
    yield "UPDATE catalog_generation SET generation=UUID() WHERE id=1; COMMIT;"


def install(products, db):
    prefix = "USE " + db + "; "
    existing = set(query(prefix + "SELECT spu_id FROM product WHERE spu_id LIKE 'EX-%'").splitlines())
    if existing:
        if existing != {p["id"] for p in products}:
            raise ValueError("存在同前缀的其他数据或不完整批次，停止写入")
        print("本批商品已存在，保留管理员修改")
    else:
        # mysql 非交互模式遇 SQL 错误即断开，整批导入随连接回滚。
        with subprocess.Popen(MYSQL, stdin=subprocess.PIPE, text=True, cwd=ROOT) as process:
            print(prefix, file=process.stdin)
            for statement in statements(products):
                print(statement, file=process.stdin)
            process.stdin.close()
            if process.wait():
                raise RuntimeError("导入失败")
    result = query(
        prefix
        + """SELECT s.sku_id FROM product_sku s JOIN product p USING(spu_id)
        JOIN inventory i USING(sku_id) JOIN sku_price q USING(sku_id)
        JOIN product_image m ON m.image_id=SUBSTRING_INDEX(p.images->>'$[0]','/',-1)
        WHERE p.spu_id LIKE 'EX-%';"""
    )
    if set(result.splitlines()) != {v["id"] for p in products for v in p["variants"]}:
        raise RuntimeError("商品、库存、报价与图片关联检查失败")
    print(
        query(
            prefix
            + """SELECT p.category_id,COUNT(DISTINCT p.spu_id),COUNT(*) FROM product p
        JOIN product_sku s USING(spu_id) GROUP BY p.category_id;"""
        )
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--trial", action="store_true")
    parser.add_argument("--fetch", action="store_true", help="仅下载缺少的官方图片并校验摘要")
    args = parser.parse_args()
    products = rows()
    check(products, args.fetch)
    if not args.apply and not args.trial:
        return
    if (
        query(
            "SELECT @@port,DATABASE(),(SELECT COUNT(*) FROM category WHERE category_id IN ('smart_watch','laptop','desktop'))"
        )
        != "13306\tsalegent\t3"
    ):
        raise ValueError("仅支持已初始化三个品类的本地开发库")
    if args.apply:
        install(products, "salegent")
        return
    db = "sg_trial_" + uuid4().hex
    query(f"CREATE DATABASE {db} CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin")
    try:
        for table in TABLES:
            query(
                f"CREATE TABLE {db}.{table} LIKE salegent.{table}; INSERT INTO {db}.{table} SELECT * FROM salegent.{table};"
            )
        install(products, db)
        install(products, db)
    finally:
        query(f"DROP DATABASE {db}")


if __name__ == "__main__":
    main()
