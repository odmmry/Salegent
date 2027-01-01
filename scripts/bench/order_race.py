"""Only invoked by check-order-race. No URL, external schema or real accounts."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from http.client import HTTPConnection
from math import ceil
from pathlib import Path
from threading import Barrier
from time import perf_counter_ns, sleep
import json
import re
import secrets
import subprocess
import sys

ROOT, MYSQL, A, B, SERVICE, MODE = sys.argv[1:]
assert re.fullmatch(r"/tmp/salegent-race\.[a-zA-Z0-9]+", ROOT) and A != B
PORTS = int(A), int(B)
HOT, SECOND = "SP-AIR13-1", "SP-AIR13-2"
SHORT = "库存不足，请重新结算"
CHANGED = "商品资料、数量、价格或库存已变动，请返回购物车重新结算"


CLIENT = [MYSQL, "--defaults-file=" + ROOT + "/client.cnf", "--protocol=socket",
          "--socket=" + ROOT + "/db.sock", "-uroot", "-Ns", "order_race"]


def sql(statement):
    data = subprocess.check_output(CLIENT + ["-e", statement], text=True)
    return [line.split("\t") for line in data.splitlines()]


def post(connection, path, cookie="", body=None):
    connection.request("POST", "/api/user/" + path, json.dumps(body or {}),
                       {"Content-Type": "application/json", "Cookie": cookie})
    response = connection.getresponse()
    raw = response.read()
    return response.status, json.loads(raw), response.getheader("Set-Cookie")


def prepare(i, path, cookie="", body=None):
    connection = HTTPConnection("127.0.0.1", PORTS[i % 2], timeout=15)
    try:
        status, obj, auth = post(connection, path, cookie, body)
        assert status == 200 and obj["code"] == 1, (path.split("/")[0], status)
        return obj["data"], auth
    finally:
        connection.close()


def register(i):
    data, header = prepare(i, "account/register",
                           body={"username": f"race_{i}", "password": secrets.token_hex(12)})
    return str(data["id"]), header.split(";")[0]


def inventory():
    return {sku: {"on_hand": int(n), "reserved": int(r), "available": int(n)-int(r)}
            for sku, n, r in sql(f"SELECT sku_id,on_hand,reserved FROM inventory "
                                 f"WHERE sku_id IN ('{HOT}','{SECOND}')")}


def counters():
    metrics = {key: int(value) for key, value in sql(
        "SELECT NAME, COUNT FROM information_schema.INNODB_METRICS WHERE STATUS='enabled' "
        "AND NAME IN ('lock_deadlocks','lock_row_lock_waits','lock_row_lock_time')")}
    assert len(metrics) == 3, metrics
    metrics["inventory_updates"] = int(sql(
        "SELECT COUNT_UPDATE FROM performance_schema.table_io_waits_summary_by_table "
        "WHERE OBJECT_SCHEMA='order_race' AND OBJECT_NAME='inventory'")[0][0])
    return metrics


def reset():
    sql("START TRANSACTION; DELETE FROM sale_order; DELETE FROM checkout_proposal; "
        f"DELETE FROM cart_item; UPDATE inventory SET reserved=0 WHERE sku_id IN ('{HOT}','{SECOND}'); COMMIT")
    assert inventory() == initial


def force_partial_rollback():
    """Block the second SKU after the snapshot read, then commit the stock change."""
    reset()
    owner, cookie = accounts[0]
    for sku in (HOT, SECOND):
        prepare(0, "cart/" + sku, cookie)
    view, _ = prepare(0, "orders/preview", cookie)
    path = "orders/confirm/" + view["proposalId"]
    connection = HTTPConnection("127.0.0.1", PORTS[1], timeout=15)
    with ThreadPoolExecutor(1) as pool, subprocess.Popen(
            CLIENT + ["--unbuffered"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as txn:
        txn.stdin.write(f"BEGIN; UPDATE inventory SET on_hand=0 WHERE sku_id='{SECOND}'; SELECT 1;\n")
        txn.stdin.flush()
        assert txn.stdout.readline().strip() == "1"
        try:
            pending = pool.submit(post, connection, path, cookie)
            # One checkout must hold A and wait on B in that same transaction.
            for _ in range(80):
                if sql("SELECT 1 FROM performance_schema.data_locks a "
                       "JOIN performance_schema.data_locks b USING(ENGINE_TRANSACTION_ID,OBJECT_SCHEMA,OBJECT_NAME) "
                       "WHERE a.OBJECT_SCHEMA='order_race' AND a.OBJECT_NAME='inventory' "
                       "AND a.LOCK_STATUS='GRANTED' AND b.LOCK_STATUS='WAITING' "
                       f"AND a.LOCK_DATA LIKE '%{HOT}%' AND b.LOCK_DATA LIKE '%{SECOND}%'"):
                    break
                sleep(.02)
            else:
                raise AssertionError("missing concurrent lock evidence")
            txn.stdin.write("COMMIT;\n")
            txn.stdin.flush()
            status, body, _ = pending.result()
        finally:
            connection.close()
    assert status == 409 and body["msg"] == SHORT
    assert sql("SELECT customer_id,sku_id,quantity FROM cart_item ORDER BY sku_id") == [
        [owner, HOT, "1"], [owner, SECOND, "1"]]
    assert not sql("SELECT 1 FROM sale_order")
    stock = inventory()
    assert stock[HOT] == initial[HOT] and stock[SECOND] == dict(on_hand=0, reserved=0, available=0)
    return dict(held_first_waited_second=True, status=status, orders=0, cart_rows=2, stock=stock)


def run(case, n, number):
    reset()
    skus = [HOT, SECOND] if case == "bundle" else [HOT]
    buyers = 1 if case == "replay" else n
    expected = 1 if case == "replay" else min(initial[k]["available"] for k in skus)

    def draft(i):
        owner, cookie = accounts[i]
        for sku in (skus if i % 2 else reversed(skus)):
            prepare(i, "cart/" + sku, cookie)
        view, _ = prepare(i, "orders/preview", cookie)
        assert [(k["skuId"], k["quantity"]) for k in view["items"]] == [(k, 1) for k in skus]
        return owner, cookie, view["proposalId"]

    with ThreadPoolExecutor(8) as pool:
        drafts = list(pool.map(draft, range(buyers)))
    assert len(set(p for _, _, p in drafts)) == buyers and inventory() == initial
    gate = Barrier(n, timeout=20)

    def confirm(i):
        owner, cookie, proposal = drafts[i % buyers]
        connection = HTTPConnection("127.0.0.1", PORTS[(i + number) % 2], timeout=15)
        try:
            connection.connect()
            gate.wait()
            start = perf_counter_ns()
            try:
                status, obj, _ = post(connection, "orders/confirm/" + proposal, cookie)
            except Exception as error:
                return start, perf_counter_ns(), type(error).__name__, None
            end = perf_counter_ns()
            data = obj.get("data") or {}
            if (status == 200 and obj.get("code") == 1 and data.get("proposalId") == proposal
                    and data.get("orderId") and data.get("status") == "PENDING_PAYMENT"):
                return start, end, "ok", (owner, proposal, data["orderId"])
            if status == 409 and obj.get("code") == 0:
                if obj.get("msg") == SHORT:
                    return start, end, "shortage", None
                if obj.get("msg") == CHANGED:
                    return start, end, "generic", None
            return start, end, "unexpected_" + str(status), None
        finally:
            connection.close()

    before = counters()
    with ThreadPoolExecutor(n) as pool:
        events = list(pool.map(confirm, range(n)))
    delta = {k: v - before[k] for k, v in counters().items()}
    starts, ends, labels, successes = zip(*events)
    actual = sql("SELECT p.customer_id,o.proposal_id,o.order_id,o.status FROM sale_order o "
                 "JOIN checkout_proposal p USING(proposal_id)")
    orders = {tuple(row[:3]) for row in actual}
    cart = sql("SELECT customer_id,sku_id,quantity FROM cart_item")
    stock = inventory()
    counts = Counter(labels)
    times = sorted((end - start) / 1e6 for start, end in zip(starts, ends))
    row = dict(case=case, concurrency=n, round=number, ok=counts["ok"], shortage409=counts["shortage"],
               generic409=counts["generic"], unexpected=n-counts["ok"]-counts["shortage"]-counts["generic"],
               orders=len(actual), distinct_returned=len(set(successes)-{None}), cart_rows=len(cart), stock=stock,
               latency_ms={f"p{p}": round(times[ceil(n*p/100)-1], 2) for p in (50, 95, 99, 100)},
               start_spread_ms=round((max(starts)-min(starts))/1e6, 2),
               in_flight_before_first_return=sum(t < min(ends) for t in starts), **delta)
    print(case, n, number, dict(counts), "orders", len(actual), "p95", row["latency_ms"]["p95"],
          file=sys.stderr, flush=True)
    assert not row["unexpected"] and not delta["lock_deadlocks"], row
    assert not counts["generic"] or MODE == "--baseline", row
    assert counts["ok"] == (n if case == "replay" else expected), row
    assert len(actual) == len(orders) == len({r[0] for r in orders}) == expected
    assert orders == set(successes)-{None} and all(r[3] == "PENDING_PAYMENT" for r in actual)
    accepted = {(a, b) for a, b, _ in orders}
    assert sorted(map(tuple, cart)) == sorted((owner, sku, "1") for owner, _, proposal in drafts
        if (owner, proposal) not in accepted for sku in skus)
    for sku, state in stock.items():
        assert state["on_hand"] == initial[sku]["on_hand"]
        assert state["reserved"] == (expected if sku in skus else 0) and state["available"] >= 0
    return row


if __name__ == "__main__":
    version, datadir = sql("SELECT VERSION(),@@datadir")[0]
    assert Path(datadir).resolve() == (Path(ROOT) / "data").resolve()
    initial = inventory()
    assert [(initial[s]["on_hand"], initial[s]["reserved"]) for s in (HOT, SECOND)] == [(8, 0), (4, 0)]
    with ThreadPoolExecutor(8) as workers:
        accounts = list(workers.map(register, range(100)))
    assert len(set(a for a, _ in accounts)) == 100
    for scenario in ("rush", "replay", "bundle"):
        run(scenario, 16, 0)
    results = [run(case, width, r) for r in (1, 2, 3) for width in (64, 100)
               for case in ("rush", "replay", "bundle")]
    print(json.dumps(dict(mysql=version, jvms=2, pool_per_jvm=4, warmup_each=16, initial=initial,
                          forced_rollback=force_partial_rollback(),
                          service_sha256=sha256((Path(ROOT)/"backend"/SERVICE).read_bytes()).hexdigest(),
                          runs=results), indent=2))
