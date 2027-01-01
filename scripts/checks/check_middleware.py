"""只在 check-gateway 配置的临时数据库和专用容器中做破坏性故障注入。"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import secrets
from statistics import median
import subprocess
import sys
from time import perf_counter, time, sleep
import urllib.error

import httpx
from redis import Redis


def compose(*args):
    project = os.environ["TEST_PROJECT"]
    assert project.startswith("salegent-test-") and os.environ["SALEGENT_MIDDLEWARE_TEST"] == "1"
    subprocess.run(["scripts/infra", "-p", project, *args], check=True, timeout=45,
                   env=dict(os.environ, SALEGENT_REDIS_PORT="0", SALEGENT_RABBIT_PORT="0"))


def bench(base, query, expected):
    """同一份商品数据，串行预热后使用连接池。MySQL 计数用独立测试库的规格模板表。"""
    count_sql = """SELECT COUNT_READ FROM performance_schema.table_io_waits_summary_by_table
        WHERE object_schema=DATABASE() AND object_name='spec_template'"""
    with httpx.Client(base_url=base, trust_env=False, timeout=8) as client:
        def fetch(_):
            start = perf_counter()
            res = client.get("product/storefront")
            elapsed = 1000 * (perf_counter()-start)
            assert res.status_code == 200 and res.json()["data"] == expected
            return elapsed
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(fetch, range(240)))
            before = int(query(count_sql))
            start = perf_counter()
            timings = sorted(pool.map(fetch, range(1200)))
            seconds = perf_counter() - start
            reads = int(query(count_sql)) - before
    return dict(n=len(timings), workers=8, requests_s=round(len(timings)/seconds,1),
                median_ms=round(median(timings),2), p95_ms=round(timings[math.ceil(.95*len(timings))-1],2),
                template_table_reads=reads)


async def lease_probe(redis):
    from app.session.lease import TurnLease
    lease = TurnLease.configured()
    key = secrets.token_hex(16)
    name = "salegent:turn:v1:" + sha256(key.encode()).hexdigest()
    # 独立进程争抢同一会话，超时必须拒绝。模拟租约过期后新进程接管。
    code = """import asyncio,sys,time
from app.session.lease import TurnLease, LeaseBusy
async def main():
    lease = TurnLease.configured()
    try:
        async with lease.hold(sys.argv[1],time.perf_counter()+.35):
            raise AssertionError("并发进入了同一会话")
    except LeaseBusy:
        pass
    finally:
        await lease.client.aclose()
asyncio.run(main())"""
    async with lease.hold(key, perf_counter()+2):
        assert redis.pttl(name) > 0
        child = await asyncio.create_subprocess_exec(sys.executable, "-c", code, key)
        assert await child.wait() == 0
        redis.set(name, "new-owner", ex=10)
    assert redis.get(name) == b"new-owner"
    await lease.client.aclose()


def exercise_infra(store, stop, bank, database, sql, call, pay, status, wait_for, base):
    assert database.startswith("paytest_")
    def query(statement):
        return sql(f"USE {database}; " + statement).strip()

    def buy():
        call("cart/SP-AIR13-1", {})
        proposal = call("orders/preview", {})["proposalId"]
        return call("orders/confirm/" + proposal, {})

    def inventory():
        return int(query("SELECT reserved FROM inventory WHERE sku_id='SP-AIR13-1'"))

    def event(order, predicate):
        return query(f"SELECT COUNT(*) FROM expiry_outbox WHERE order_id='{order}' AND {predicate}") == "1"

    def measured_close(row):
        wait_for(lambda: status(row['orderId'])=="CLOSED", seconds=38)
        return round(time()-row["deadline"], 2)

    def product():
        return call("product/storefront")

    def variant():
        return next(v for g in product()["groups"] for v in g["variants"] if v["skuId"]=="SP-AIR13-1")

    report = {}
    gateway = bank()
    app = store(SALEGENT_REDIS_ENABLED="false", SALEGENT_RABBIT_ENABLED="false",
                SALEGENT_ORDER_PAYMENTSECONDS="6", SALEGENT_ORDER_SWEEPSTARTMS="11000")
    call("account/register", {"username":"middleware_test","password":secrets.token_hex(12)})
    initial = inventory()
    old = buy()
    assert old["deadline"]-old["createdAt"]==6
    report["sweep_lag_s"] = measured_close(old)
    assert inventory()==initial and query("SELECT COUNT(*) FROM expiry_outbox")=="0"
    expected = product()
    report["mysql"] = bench(base, query, expected)
    print("PASS baseline", report)
    stop(app)

    def integrated(local="true", sweep="180000"):
        return store(SALEGENT_REDIS_ENABLED="true", SALEGENT_REDIS_LOCAL=local, SALEGENT_RABBIT_ENABLED="true",
                     SALEGENT_ORDER_PAYMENTSECONDS="6", SALEGENT_ORDER_SWEEPSTARTMS=sweep)
    app = integrated("false")
    os.environ["SALEGENT_REDIS_ENABLED"]="true"
    redis = Redis(host="127.0.0.1",port=int(os.environ["SALEGENT_REDIS_PORT"]),
                  password=os.environ["SALEGENT_REDIS_PASSWORD"],socket_timeout=1)
    asyncio.run(lease_probe(redis))
    print("PASS 两进程不能同时进入会话，过期持有人无法删除接手者的锁")
    assert product()==expected
    key = "salegent:catalog:v1:" + query("SELECT generation FROM catalog_generation")
    wait_for(lambda: redis.ttl(key) > 0 or bool(product() and redis.ttl(key)>0), seconds=12)
    report["redis"] = bench(base, query, expected)
    assert report["mysql"]["template_table_reads"] > 0 and report["redis"]["template_table_reads"] == 0
    print("PASS redis", report["redis"])
    stop(app)
    hits = redis.info("stats")["keyspace_hits"]
    app = integrated()
    assert product() == expected and redis.info("stats")["keyspace_hits"] > hits
    report["local_redis"] = bench(base, query, expected)
    assert report["local_redis"]["template_table_reads"] == 0
    print("PASS JVM 进程重启后从 Redis 复用目录", report["local_redis"])
    old = variant()
    query("UPDATE sku_price SET price_fen=price_fen+100 WHERE sku_id='SP-AIR13-1'")
    assert variant()["totalFen"] == old["totalFen"]+100
    query("UPDATE product_sku SET status=0 WHERE sku_id='SP-AIR13-1'")
    assert not any(v['skuId']=='SP-AIR13-1' for g in product()['groups'] for v in g['variants'])
    query("""UPDATE product_sku SET status=1 WHERE sku_id='SP-AIR13-1';
             START TRANSACTION; UPDATE product SET name='新版电脑' WHERE spu_id=(SELECT spu_id FROM product_sku WHERE sku_id='SP-AIR13-1');
             UPDATE catalog_generation SET generation=UUID(); COMMIT;""")
    assert any(g["model"]["name"]=="新版电脑" for g in product()["groups"])
    print("PASS 热缓存不遮挡改价、上下架及商品版本变化")
    query("UPDATE catalog_generation SET generation=UUID()")
    compose("pause","redis")
    try:
        assert variant()["available"]==old["available"]
        assert variant()["totalFen"]==old["totalFen"]+100
    finally:
        compose("unpause","redis")
    query("UPDATE catalog_generation SET generation=UUID()")
    new_key = "salegent:catalog:v1:" + query("SELECT generation FROM catalog_generation")
    sleep(3.1)
    assert product() and redis.exists(new_key)
    print("PASS Redis 暂停时回源，恢复后重新填充")
    # 数据库写入事件故障必须使下单、购物车和预占同时回滚。
    call("cart/SP-AIR13-1", {})
    draft = call("orders/preview", {})["proposalId"]
    query("CREATE TRIGGER test_reject_event BEFORE INSERT ON expiry_outbox FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='test reject'")
    try:
        try:
            call("orders/confirm/"+draft,{})
            raise AssertionError("事件写入失败却创建了订单")
        except urllib.error.HTTPError as error:
            assert error.code==500
    finally:
        query("DROP TRIGGER test_reject_event")
    assert inventory()==initial and len(call("orders"))==1 and len(call("cart")["items"])==1
    print("PASS Outbox 插入失败时整笔下单回滚")
    row = call("orders/confirm/"+draft,{})
    oid = row["orderId"]
    assert inventory()==initial+1 and variant()["available"]==old["available"]-1
    wait_for(lambda: event(oid,"published_at IS NOT NULL"))
    # 复现代理收到消息、发布端确认记录丢失后的重复投递。
    query(f"UPDATE expiry_outbox SET published_at=NULL,next_attempt=0 WHERE order_id='{oid}'")
    wait_for(lambda: event(oid,"attempts>=2 AND published_at IS NOT NULL"))
    report["queue_lag_s"] = measured_close(row)
    assert event(oid,"handled_at IS NOT NULL") and inventory()==initial
    log = Path(".tools/gateway-test.log")
    wait_for(lambda:"expiry_queue duplicate_or_unknown" in log.read_text(errors="ignore"))
    assert inventory()==initial
    print("PASS 重投两次，只释放一次库存，关单延迟", report["queue_lag_s"])
    paid,_ = pay("SUCCESS")
    wait_for(lambda: status(paid)=="PAID")
    wait_for(lambda: event(paid,"handled_at IS NOT NULL"))
    assert status(paid)=="PAID"
    print("PASS 已付款订单收到延时消息仍保留付款状态")
    reserved = inventory()
    compose("exec","-T","rabbit","rabbitmqctl","stop_app")
    try:
        offline = buy()["orderId"]
        assert event(offline,"published_at IS NULL") and inventory()==reserved+1
        stop(app)
    finally:
        compose("exec","-T","rabbit","rabbitmqctl","start_app")
    app = integrated()
    wait_for(lambda: event(offline,"handled_at IS NOT NULL"))
    assert status(offline)=="CLOSED" and inventory()==reserved
    print("PASS RabbitMQ 不可用时下单并杀掉商城，重启后从未投递事件恢复")
    # 付款正在核实时不能释放。回执已经完成，支付后来失败时要由常规扫描再次核对。
    stop(gateway)
    uncertain, _ = pay("DECLINE")
    wait_for(lambda: event(uncertain, "handled_at IS NOT NULL"))
    assert status(uncertain) == "PAYMENT_VERIFYING" and inventory() == reserved + 1
    bank()
    wait_for(lambda: status(uncertain) == "PENDING_PAYMENT", seconds=32)
    assert inventory() == reserved + 1
    stop(app)
    integrated(sweep="1000")
    wait_for(lambda: status(uncertain) == "CLOSED")
    assert event(uncertain, "handled_at IS NOT NULL") and inventory() == reserved
    print("PASS 到期时支付核实中保留预占，网关恢复后判定失败，普通扫描再关单释放")
    Path(".tools/middleware-report.json").write_text(json.dumps(report,indent=2)+"\n")
