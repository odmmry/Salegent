"""为本机压测准备独立商品库。只复制品类定义，不复制日常库的用户、交易或商品。"""
import json
import os
from pathlib import Path
import random
import secrets
import subprocess
import sys
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]
DB = "salegent_bench_100k"
USER = "sgbench100k"
KEY = ROOT / ".tools/db/bench100k-reader"
MYSQL = ["scripts/mysql-local", "sql", "-Ns"]
MODELS = 20_000
BRANDS = ["云杉", "星帆", "澜川", "松野", "极光", "清禾", "远星", "北辰", "光年", "山海", "逐风", "溪谷"]
CONFIGS = [(8, "256GB", 0), (16, "512GB", 500), (16, "1TB", 800),
           (32, "1TB", 1600), (64, "2TB", 3200)]


def sql(text):
    return subprocess.check_output(MYSQL, input=text, text=True).strip()


def records(rng, i):
    """型号内共享平台，按内存、容量或款式区分配置。不同品类穿插排列，便于测游标和筛选。"""
    category = "laptop" if i % 20 < 12 else "desktop" if i % 20 < 17 else "smart_watch"
    spu = f"LAB-{i:05}"
    brand = rng.choice(BRANDS)
    label = {"laptop": "笔记本", "desktop": "台式机", "smart_watch": "手表"}[category]
    name = f"模拟{label} {i:05}"
    base = {"form": category, "family": name}
    if category == "smart_watch":
        price = rng.randrange(299, 2500, 100)
        base.update(screen_size=rng.choice([1.43, 1.75, 1.82]), typical_days=rng.randint(6, 20),
                    aod_days=rng.randint(2, 5), heart_rate=True, android_min=rng.randint(8, 11),
                    ios_min=rng.randint(12, 16), wrist_min_mm=130, wrist_max_mm=210,
                    case_weight_g=rng.randint(25, 65))
    else:
        tier = rng.randrange(4)
        price = 2299 + tier * 1800 + rng.randrange(0, 1400, 100)
        base.update(os=rng.choice(["Windows 11", "Windows 11 Pro", "Linux"]),
                    cpu=["Core i3", "Ryzen 5", "Core i7", "Ryzen 9"][tier],
                    gpu=["集成显卡", "集成显卡", "RTX 4060", "RTX 4070"][tier],
                    weight_g=rng.randint(1050, 2650) if category == "laptop" else rng.randint(3500, 12500))
        if category == "laptop":
            base.update(screen_size=rng.choice([13.3, 14, 15.6, 16]))
        else:
            base.update(power_w=[300, 450, 650, 750][tier])
    yield "product", (spu, category, brand, name, "[]", i)
    for j, (ram, disk, extra) in enumerate(CONFIGS):
        sku = f"{spu}-{j+1}"
        if category == "smart_watch":
            attrs = dict(base, watch_finish=["黑", "白", "蓝", "粉", "灰"][j],
                         strap_material="尼龙" if j % 2 else "氟橡胶")
            extra = 20 * j
        else:
            attrs = dict(base, ram_gb=ram, ssd_label=disk)
        yield "product_sku", (sku, spu, json.dumps(attrs, ensure_ascii=False), j + 1)
        yield "sku_price", (sku, (price + extra) * 100, rng.choice([0, 0, 0, 1500, 2500]), 1)
        yield "inventory", (sku, rng.randint(1, 120), 0)


def populate():
    # 每批构造 200 个型号。整份目录一次提交，生成或导入中断时由 MySQL 回滚。
    rng = random.Random(20261228)
    columns = {"product": "spu_id,category_id,brand,name,images,sort_order",
               "product_sku": "sku_id,spu_id,attributes,sort_order",
               "sku_price": "sku_id,price_fen,shipping_fen,quote_version",
               "inventory": "sku_id,on_hand,reserved"}

    def literal(v):
        return str(v) if isinstance(v, int) else "'" + v.replace("'", "''") + "'"

    with subprocess.Popen(MYSQL, stdin=subprocess.PIPE, text=True) as process:
        out = process.stdin
        print(f"USE {DB}; SET SESSION sql_mode='STRICT_ALL_TABLES,NO_BACKSLASH_ESCAPES'; START TRANSACTION;", file=out)
        for table in ("spec_template", "category", "attribute_definition", "product_type_attribute"):
            print(f"INSERT INTO {table} SELECT * FROM salegent.{table};", file=out)
        for start in range(0, MODELS, 200):
            rows = {table: [] for table in columns}
            for i in range(start, min(start + 200, MODELS)):
                for table, values in records(rng, i):
                    rows[table].append("(" + ",".join(map(literal, values)) + ")")
            for table, batch in rows.items():
                print(f"INSERT INTO {table} ({columns[table]}) VALUES " + ",".join(batch) + ";", file=out)
        print("UPDATE catalog_generation SET generation=UUID() WHERE id=1; COMMIT;", file=out)
        out.close()
        if process.wait():
            raise SystemExit("目录导入失败，请检查 MySQL 日志")


def prepare():
    if sql("SELECT @@port") != "13306":
        raise SystemExit("只允许项目自带的 MySQL 实例")
    if sql("SELECT COUNT(*) FROM category WHERE category_id IN ('laptop','desktop','smart_watch')") != "3":
        raise SystemExit("请先用 scripts/dev --mysql 初始化三类商品元数据")
    exists = sql(f"SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name='{DB}'")
    if exists == "0":
        sql(f"CREATE DATABASE {DB} CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;")
        sql(f"USE {DB}; CREATE TABLE bench_marker (version INT PRIMARY KEY); INSERT INTO bench_marker VALUES(1);")
    if sql(f"SELECT version FROM {DB}.bench_marker") != "1":
        raise SystemExit("压测库标记不匹配，停止")
    for file in sorted(Path("backend/sql").glob("*.sql")):
        sql(f"USE {DB};\n" + file.read_text())
    if sql(f"SELECT COUNT(*) FROM {DB}.product") == "0":
        populate()
    if not KEY.exists():
        with KEY.open("x") as file:
            file.write(secrets.token_hex(24))
    secret = KEY.read_text().strip()
    if len(secret) != 48 or not all(c in "0123456789abcdef" for c in secret):
        raise SystemExit("压测库凭据格式错误")
    sql(f"CREATE USER IF NOT EXISTS '{USER}'@'127.0.0.1' IDENTIFIED BY '{secret}';"
        f"GRANT SELECT ON `salegent\\_bench\\_100k`.* TO '{USER}'@'127.0.0.1';")
    counts = sql(f"""USE {DB};
        SELECT p.category_id, COUNT(DISTINCT p.spu_id), COUNT(*)
        FROM product p JOIN product_sku s USING(spu_id)
        JOIN inventory i USING(sku_id) JOIN sku_price q USING(sku_id)
        WHERE p.status=1 AND s.status=1 AND i.on_hand>i.reserved AND q.price_fen>0
        GROUP BY p.category_id ORDER BY p.category_id;""")
    print("category\tSPU\tSKU\n" + counts)
    if counts.splitlines() != ["desktop\t5000\t25000", "laptop\t12000\t60000", "smart_watch\t3000\t15000"]:
        raise SystemExit("数据校验未通过，未覆盖已有记录")


def serve(port=18180, pool=4, metadata=False):
    """复用商城的 Java 查询接口，只读账号和单独的端口，不接入日常支付、物流或缓存。"""
    os.chdir(ROOT)
    java = Path(".tools/amazon-corretto-21.jdk/Contents/Home/bin/java")
    jar = "backend/salegent-server/target/salegent-server-0.1.0.jar"
    env = dict(PATH=os.environ["PATH"], HOME=os.environ["HOME"], LANG="en_US.UTF-8",
               SPRING_PROFILES_ACTIVE="mysql", SERVER_PORT=str(port),
               SPRING_DATASOURCE_HIKARI_MAXIMUMPOOLSIZE=str(pool),
               SALEGENT_CANDIDATE_METADATA_CACHE=str(metadata).lower(),
               SPRING_DATASOURCE_URL=f"jdbc:mysql://127.0.0.1:13306/{DB}?sslMode=REQUIRED&characterEncoding=UTF-8",
               SPRING_DATASOURCE_USERNAME=USER, SALEGENT_DB_PASSWORD=KEY.read_text().strip(),
               SALEGENT_GATEWAY_WORKER="false", SALEGENT_GATEWAY_URL="http://127.0.0.1:1",
               SALEGENT_TRACKING_URL="http://127.0.0.1:1", SALEGENT_TRACKING_INTERVAL_MS="2592000000",
               SALEGENT_ORDER_SWEEPSTARTMS="2592000000",
               SALEGENT_JWT_KEY=secrets.token_hex(32), SALEGENT_GATEWAY_KEY=secrets.token_hex(32),
               SALEGENT_TRACKING_KEY=secrets.token_hex(32))
    os.execvpe(str(java) if java.exists() else "java", ["java", "-Xmx768m", "-jar", jar], env)


def verify(port=18180, compare_port=None):
    """逐页比对 Java 输出与独立 SQL 的 SKU 集合，包括含运费的预算边界。"""
    root = f"http://127.0.0.1:{port}/api/user/product/"
    cases = [
        ("all", {"filters": []}, "1=1"),
        ("laptop", {"category": "laptop", "budgetFen": 800000,
                    "filters": [{"field": "ram_gb", "operator": "gte", "value": 32}]},
         "p.category_id='laptop' AND q.price_fen+q.shipping_fen<=800000 "
         "AND CAST(s.attributes->>'$.ram_gb' AS UNSIGNED)>=32"),
    ]
    for label, query, where in cases:
        expected = set(sql(f"""USE {DB};
            SELECT s.sku_id FROM product_sku s JOIN product p USING(spu_id)
            JOIN inventory i USING(sku_id) JOIN sku_price q USING(sku_id)
            WHERE s.status=1 AND p.status=1 AND i.on_hand>i.reserved AND {where};""").splitlines())
        if not expected or (label == "all" and len(expected) != 100000):
            raise ValueError(f"{label}: 意外的基准数量 {len(expected)}")
        count = len(expected)
        pages = 0
        while True:
            req = Request(root + "search", data=json.dumps(query).encode(),
                          headers={"Content-Type": "application/json"})
            with urlopen(req, timeout=15) as response:
                raw = response.read()
                data = json.loads(raw)["data"]
            if compare_port:
                check = Request(f"http://127.0.0.1:{compare_port}/api/user/product/search",
                                data=req.data, headers={"Content-Type": "application/json"})
                with urlopen(check, timeout=15) as other:
                    if other.read() != raw:
                        raise ValueError(f"{label}: 第 {pages+1} 页缓存与基线不一致")
            pages += 1
            items = [v["skuId"] for group in data["groups"] for v in group["variants"]]
            if not 1 <= len(items) <= 128 or min(items) <= query.get("after", ""):
                raise ValueError(f"{label}: 页大小或游标错误")
            for sku in items:
                if sku not in expected:
                    raise ValueError(f"{label}: 重复或多出的 SKU {sku}")
                expected.remove(sku)
            if not data.get("next"):
                break
            if data["next"] != max(items) or len(items) != 128:
                raise ValueError(f"{label}: 翻页不完整")
            query["after"] = data["next"]
        if expected:
            raise ValueError(f"{label}: 漏掉 {len(expected)} 个 SKU")
        print(f"{label}: {count} SKUs, {pages} pages, no duplicate or missing IDs")


if __name__ == "__main__":
    os.chdir(ROOT)
    os.umask(0o077)
    if sys.argv[1:] == ["seed"]:
        prepare()
    elif sys.argv[1:] == ["serve"]:
        serve()
    elif sys.argv[1:] == ["verify"]:
        verify()
    else:
        raise SystemExit("usage: python3 scripts/bench/catalog_100k.py seed|serve|verify")
