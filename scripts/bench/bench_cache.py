"""从 scripts/bench/cache-lab 启动。每个配置独立 JVM，轮换请求顺序，任一时刻仅压一个实例。"""

import json
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import httpx
from redis import Redis

MODES = ("mysql", "jvm", "redis", "both")
# 四组平衡排列，避免每次总让某组排在最后。
ORDERS = ((0, 1, 3, 2), (1, 2, 0, 3), (2, 3, 1, 0), (3, 0, 2, 1), (2, 0, 3, 1))


def process_stats(pid):
    """macOS 的进程累计 CPU 时间和当前驻留集，CPU 100% 等于一个核心。"""
    line = subprocess.check_output(
        ["ps", "-o", "time=,rss=", "-p", str(pid)], text=True
    )
    stamp, rss = line.split()
    total = 0
    for field in stamp.split(":"):
        total = total * 60 + float(field)
    return total, round(int(rss) / 1024, 1)


def run(database, sql, store, port):
    if not re.fullmatch(r"paytest_[a-f0-9]{12}", database) or not re.fullmatch(
        r"salegent-test-[a-f0-9]{12}", os.environ["TEST_PROJECT"]
    ):
        raise ValueError("需要临时测试环境")
    phase = os.getenv("CACHE_PHASE", "smoke")
    if phase not in {"smoke", "primary", "scale", "gradient", "faults"}:
        raise ValueError(phase)
    root = Path(".tools/cache-lab") / f"{phase}-{time.strftime('%Y%m%d-%H%M%S')}"
    root.mkdir(parents=True)
    print("out:", root)
    redis = Redis(
        host="127.0.0.1",
        port=int(os.environ["SALEGENT_REDIS_PORT"]),
        password=os.environ["SALEGENT_REDIS_PASSWORD"],
        socket_timeout=2,
    )
    assert redis.ping()

    def query(q):
        return sql(f"USE {database}; " + q)

    urls, pids = {}, {}
    for name in MODES:
        p = port()
        app = store(
            SERVER_PORT=p,
            SALEGENT_REDIS_ENABLED=str(name in ("redis", "both")).lower(),
            SALEGENT_REDIS_LOCAL=str(name in ("jvm", "both")).lower(),
            SALEGENT_GATEWAY_WORKER="false",
            SALEGENT_RABBIT_ENABLED="false",
            SALEGENT_TRACKING_INTERVAL_MS="7200000",
            SALEGENT_ORDER_SWEEPSTARTMS="7200000",
            JAVA_TOOL_OPTIONS="-Xms64m -Xmx320m -XX:ActiveProcessorCount=2",
        )
        urls[name] = f"http://127.0.0.1:{p}/api/user/product/storefront"
        pids[name] = app.pid

    def counts():
        # 视图内每次查询涉及的模板行数可能变化，按 SELECT 的执行次数统计。
        return int(
            query("""SELECT COALESCE(SUM(COUNT_STAR),0)
        FROM performance_schema.events_statements_summary_by_digest
        WHERE SCHEMA_NAME=DATABASE() AND DIGEST_TEXT LIKE 'SELECT%FROM%product_type_fields%'""")
        )

    def stats():
        info = redis.info("stats")
        return (counts(), info["keyspace_hits"], info["keyspace_misses"])

    def benchmark(mode, workers, seconds, warmup, idx):
        ref = root / (mode + ".body")
        cmd = [
            "node",
            "scripts/bench/cache_load.cjs",
            urls[mode],
            str(workers),
            str(seconds),
            str(warmup),
            str(ref),
        ]
        with subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        ) as proc:
            try:
                if proc.stdout.readline().strip() != "ready":
                    raise RuntimeError("预热失败")
                before = stats()
                cpu, rss = process_stats(pids[mode])
                data = json.loads(proc.communicate("start\n", timeout=seconds + 35)[0])
                used, final_rss = process_stats(pids[mode])
                loads, hits, misses = [b - a for a, b in zip(before, stats())]
            finally:
                if proc.poll() is None:
                    proc.kill()
        data.update(
            mode=mode,
            workers=workers,
            warmup=warmup,
            round=idx,
            sku=sku,
            bytes=ref.stat().st_size,
            spec_selects=loads,
            redis_hits=hits,
            redis_misses=misses,
            java_cpu_pct=round((used - cpu) * 100 / data["seconds"], 1),
            rss_before_mb=rss,
            rss_after_mb=final_rss,
        )
        print(json.dumps(data))
        with (root / "runs.jsonl").open("a") as out:
            print(json.dumps(data), file=out)
        assert data["n"] and data["errors"] == data["mismatches"] == 0
        if mode == "mysql":
            assert loads > 0
        if mode == "redis" and not hits:
            print("WARNING: no Redis hits, inspect fallback")
        if mode == "jvm":
            assert hits + misses == 0 and loads < data["n"]

    def prepare():
        expected = None
        for mode in MODES:
            response = httpx.get(
                urls[mode], timeout=20, trust_env=False
            ).raise_for_status()
            body = response.json()
            assert body["code"] == 1
            if expected is None:
                expected = body
            assert body == expected, mode
            (root / (mode + ".body")).write_bytes(response.content)
        return sum(len(group["variants"]) for group in expected["data"]["groups"])

    sku = prepare()
    print("Visible SKU:", sku)
    if phase in ("primary", "smoke"):
        full = phase == "primary"
        for idx, order in enumerate(ORDERS if full else ORDERS[:1], 1):
            for which in order:
                benchmark(
                    MODES[which],
                    8,
                    60 if full else 2,
                    30 if full and idx == 1 else (3 if full else 1),
                    idx,
                )
    elif phase == "gradient":
        for idx, order in enumerate(ORDERS[:3], 1):
            for concurrency in (1, 32, 64):
                for which in order:
                    benchmark(MODES[which], concurrency, 10, 3, idx)
    elif phase == "scale":
        for target in (1000, 10000):
            expand(query, target - sku, sku)
            sku = prepare()
            assert sku == target
            for idx, order in enumerate(ORDERS[:3], 1):
                for which in order:
                    benchmark(MODES[which], 8, 10, 3, idx)
    else:
        faults(urls, query, redis, counts, root)
    print("PASS", phase)


def expand(query, extra, offset):
    """只扩临时库。每批新增一百个型号，沿用已校验的笔记本属性，独立价格、库存与 SKU。"""
    assert extra > 0 and offset + extra <= 10000
    prefix = f"LAB{offset}-"
    query(f"""
    SET SESSION cte_max_recursion_depth=10001;
    START TRANSACTION;
    INSERT INTO product(spu_id,category_id,brand,name,images,sort_order)
    WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM seq WHERE n<100)
    SELECT CONCAT('{prefix}',n),'laptop','Mock',CONCAT('样机{offset}-',n),images,{offset}+n
    FROM seq JOIN product ON spu_id=(SELECT spu_id FROM product_sku WHERE sku_id='SP-AIR13-1');
    INSERT INTO product_sku(sku_id,spu_id,attributes,sort_order)
    WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM seq WHERE n<{extra})
    SELECT CONCAT('{prefix}',n),CONCAT('{prefix}',1+MOD(n,100)),attributes,n
    FROM seq JOIN product_sku ON sku_id='SP-AIR13-1';
    INSERT INTO sku_price SELECT sku_id,500000+sort_order,0,1 FROM product_sku WHERE sku_id LIKE '{prefix}%';
    INSERT INTO inventory SELECT sku_id,4,1 FROM product_sku WHERE sku_id LIKE '{prefix}%';
    UPDATE catalog_generation SET generation=UUID();
    COMMIT;""")


def faults(urls, query, redis, counts, root):
    """热目录更新、并发冷填充、Redis 中断及恢复。每步检查用户可见值。"""
    from check_middleware import compose

    # 仅允许对启动脚本生成的测试容器执行故障注入。
    assert os.environ.get("SALEGENT_MIDDLEWARE_TEST") == "1"

    def get(mode="both"):
        r = httpx.get(urls[mode], trust_env=False, timeout=15).raise_for_status()
        return r.json()["data"]

    def air(body):
        return next(
            v
            for g in body["groups"]
            for v in g["variants"]
            if v["skuId"] == "SP-AIR13-1"
        )

    old = air(get())
    query("""START TRANSACTION;
          UPDATE sku_price SET price_fen=price_fen+100 WHERE sku_id='SP-AIR13-1';
          UPDATE inventory SET reserved=reserved+1 WHERE sku_id='SP-AIR13-1'; COMMIT;""")
    updated = air(get())
    assert (
        updated["totalFen"] == old["totalFen"] + 100
        and updated["available"] == old["available"] - 1
    )
    query("""START TRANSACTION;
          UPDATE product SET name='更新后的机型' WHERE spu_id=(SELECT spu_id FROM product_sku WHERE sku_id='SP-AIR13-1');
          UPDATE catalog_generation SET generation=UUID(); COMMIT;""")

    def burst():
        ready = Barrier(32, timeout=20)

        def simultaneous(_):
            ready.wait()
            return get()

        before = counts()
        with ThreadPoolExecutor(32) as pool:
            batch = list(pool.map(simultaneous, range(32)))
        reads = counts() - before
        assert reads == 1 and all(item == batch[0] for item in batch), reads
        assert any(g["model"]["name"] == "更新后的机型" for g in batch[0]["groups"])
        return batch, reads

    batch, reads = burst()
    print("PASS 32 concurrent requests, fresh version, one template query")
    # 仅在临时 Redis 缩短当前键的 TTL，JVM 自然到期，再放行同一批客户端。
    key = "salegent:catalog:v1:" + query("SELECT generation FROM catalog_generation")
    assert redis.expire(key, 1)
    time.sleep(31)
    assert not redis.exists(key)
    refresh, cold_reads = burst()
    assert refresh == batch and redis.ttl(key) > 0
    print("PASS expired L1 and L2, one refill")
    # 另一 JVM 先填入 Redis，双层实例应能直接共享。再与本地单层实例对比。
    query("UPDATE catalog_generation SET generation=UUID()")
    assert get("redis") == batch[0]
    before = counts()
    hits = redis.info("stats")["keyspace_hits"]
    assert get() == batch[0] and redis.info("stats")["keyspace_hits"] > hits
    assert counts() == before
    assert get("jvm") == batch[0] and counts() == before + 1
    print("PASS warm L2 across processes vs cold JVM")
    query("UPDATE catalog_generation SET generation=UUID()")
    before = counts()
    compose("pause", "redis")
    try:
        assert get() == batch[0]
    finally:
        compose("unpause", "redis")
    assert counts() > before
    query("UPDATE catalog_generation SET generation=UUID()")
    key = "salegent:catalog:v1:" + query("SELECT generation FROM catalog_generation")
    time.sleep(3.3)
    assert get() == batch[0] and redis.ttl(key) > 0
    results = {
        "price_and_stock_fresh": True,
        "version_refreshed": True,
        "concurrent_requests": len(batch),
        "spec_selects": reads,
        "ttl_expiry_spec_selects": cold_reads,
        "cross_jvm_redis_hit": True,
        "cross_jvm_spec_selects": {"both": 0, "jvm": 1},
        "redis_pause_fallback": True,
        "redis_recovered": True,
    }
    (root / "checks.json").write_text(json.dumps(results, indent=2) + "\n")
