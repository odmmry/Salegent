"""跨进程故障演练。只使用临时商城库和独立网关文件，结束时回收测试资源。"""
from concurrent.futures import ThreadPoolExecutor
import http.cookiejar
import sys
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/data"))
sys.path.insert(0, str(ROOT / "scripts/bench"))
from seed_employees import seed

os.chdir(ROOT)
database = "paytest_" + secrets.token_hex(6)
password = secrets.token_hex(24)
carrier_db = database + "_track"
carrier_key = secrets.token_hex(32)
carrier_password = secrets.token_hex(24)

cookies = http.cookiejar.CookieJar()
client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookies))


def sql(statement):
    return subprocess.check_output(["scripts/mysql-local", "sql", "-Ns"], input=statement, text=True).strip()


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return str(s.getsockname()[1])


def wait_for(test, seconds=25):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if test():
                return
        except OSError:
            pass
        time.sleep(.25)
    raise TimeoutError("未在预期时间内恢复")


def call(path, data=None):
    body = None if data is None else json.dumps(data).encode()
    request = urllib.request.Request(base + path, body, {"Content-Type": "application/json"})
    with client.open(request, timeout=5) as response:
        return json.load(response)["data"]


def pay(scenario):
    call("cart/SP-AIR13-1", {})
    draft = call("orders/preview", {})
    order = call("orders/confirm/" + draft["proposalId"], {})
    endpoint = "orders/" + order["orderId"] + "/payments"
    body = {"requestId": str(uuid.uuid4()), "scenario": scenario}
    payment = call(endpoint, body)
    assert payment == call(endpoint, body)
    return order["orderId"], payment


def status(order):
    return next(o["status"] for o in call("orders") if o["orderId"] == order)


def stop(proc):
    if proc.poll() is None:
        proc.kill()
        proc.wait(timeout=10)


def check_tracking(app, carrier, store, tracking, bank):
    """真实进程故障演练。只有临时库与临时用户参与，生产环境不开放通知模拟入口。"""
    bank()
    token = staff("employees/login", data={"username":"warehouse", "password":password})["token"]
    call("account/register", {"username":"tracking_buyer","password":secrets.token_hex(12)})

    def advance(oid, stage, expected=200):
        return staff(f"shipments/{oid}/{stage}", token, method="PUT", expected=expected)

    def ship():
        oid, _ = pay("SUCCESS")
        wait_for(lambda: status(oid) == "PAID")
        advance(oid, "SHIPPING")
        row = advance(oid, "SHIPPED")
        return oid, row["trackingNo"], row["events"][-1]["time"]

    def internal(path, data=None, method="GET", expected=200, auth=True):
        headers = {"Content-Type":"application/json"}
        if auth:
            headers["X-Tracking-Key"] = carrier_key
        req = urllib.request.Request(carrier_url + "/internal/v1/" + path,
            json.dumps(data).encode() if data is not None else None, headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as response:
                assert response.status == expected, (path, response.status)
                body = response.read()
                return json.loads(body) if body else None
        except urllib.error.HTTPError as exc:
            assert exc.code == expected, (path, exc.code, expected)

    first, number, shipped = ship()
    second, other_number, other_time = ship()
    def buyer():
        return next(o for o in call("orders") if o["orderId"] == first)

    internal("tracks/" + number, expected=401, auth=False)
    internal("tracks/" + number + "/DELIVERED", {"shippedAt": shipped}, "PUT", 401, auth=False)
    outsider = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    outsider.open(urllib.request.Request(base + "account/register", json.dumps({
        "username":"second_buyer", "password":secrets.token_hex(12)}).encode(), {"Content-Type":"application/json"}))
    assert json.load(outsider.open(base + "orders"))["data"] == []
    assert call(f"refunds/{first}/options")["mode"] == "NONE"
    stop(carrier)
    wait_for(lambda: buyer()["trackingDelayed"])
    advance(first, "IN_TRANSIT", 503)
    assert status(first) == "SHIPPED" and len(buyer()["events"]) == 2
    assert call("product/storefront")["groups"]
    print("PASS 轨迹权限、用户隔离、停服期间保留订单和历史时间、拒绝伪造进度", flush=True)
    carrier = tracking()
    wait_for(lambda: not buyer()["trackingDelayed"])
    stop(app)

    def notify(stage):
        return internal("tracks/" + number + "/" + stage,
                        {"shippedAt":shipped, "occurredAt":shipped + 1}, "PUT")

    with ThreadPoolExecutor(8) as pool:
        duplicates = list(pool.map(notify, ["DELIVERED"] * 8))
    assert all(item == duplicates[0] for item in duplicates) and duplicates[0]["revision"] == 1
    internal("tracks/" + number + "/DELIVERED", {"shippedAt":shipped, "occurredAt":shipped}, "PUT", 409)
    internal("tracks/" + number + "/IN_TRANSIT", {"shippedAt":shipped, "occurredAt":shipped-1}, "PUT", 400)
    merged = internal("tracks/" + number + "/IN_TRANSIT", {"shippedAt":shipped,"occurredAt":shipped}, "PUT")
    assert merged["revision"] == 2 and merged["deliveredAt"] == shipped + 1
    internal("receipts", [{"trackingNo":number,"revision":1}], "POST")
    internal("tracks/" + other_number + "/DELIVERED", {"shippedAt":other_time}, "PUT")
    assert len(internal("pending")) == 2
    # 制造首批 50 条未绑定运单，第二页的真实签收仍应恢复。只在临时物流库内注入。
    fake = ",".join(f"('SIM-{i:032X}',{shipped},{shipped},1)" for i in range(1,51))
    sql(f"USE {carrier_db}; INSERT INTO carrier_track(tracking_no,shipped_at,transit_at,revision) VALUES {fake}")
    stop(carrier)
    tracking()
    assert internal("tracks/" + number) == merged and len(internal("pending")) == 50
    store()
    wait_for(lambda: status(first) == status(second) == "DELIVERED")
    sql(f"USE {carrier_db}; DELETE FROM carrier_track WHERE tracking_no LIKE 'SIM-000000000000000000000000000000%'")
    wait_for(lambda: not internal("pending"))
    assert [item["status"] for item in buyer()["events"]] == ["SHIPPING","SHIPPED","IN_TRANSIT","DELIVERED"]
    # 重放已提交但假设确认丢失的批次，验证重复入库不会重写时间或触发额外状态推进。
    sql(f"USE {carrier_db}; UPDATE carrier_track SET pending=TRUE WHERE tracking_no='{number}'")
    wait_for(lambda: not internal("pending"))
    assert len(buyer()["events"]) == 4
    assert advance(first, "IN_TRANSIT")["status"] == "DELIVERED"
    assert status(second) == "DELIVERED"
    advance(second, "COMPLETED")
    internal("tracks/" + other_number + "/IN_TRANSIT", {"shippedAt":other_time, "occurredAt":other_time}, "PUT")
    wait_for(lambda: not internal("pending"))
    second_row = next(o for o in call("orders") if o["orderId"] == second)
    assert second_row["status"] == "COMPLETED" and len(second_row["events"]) == 5
    assert call(f"refunds/{first}/options")["mode"] == "RETURN"
    print("PASS 首批 50 条异常运单未阻塞第二批真实签收，丢失确认后重放无重复事件", flush=True)
    print("PASS 并发重复签收、冲突与乱序通知、过期确认、双进程重启、积压恢复、补录不回退", flush=True)


def check_shipping(order):
    """在临时库内注入第二件商品预占异常，再模拟多名仓库人员同时确认出库。"""
    def advance(stage, auth=True):
        headers = {"Authorization": "Bearer " + admin_token} if auth else {}
        request = urllib.request.Request(server + "/api/admin/shipments/" + order + "/" + stage,
                                         method="PUT", headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=8) as result:
                return json.load(result)["data"]
        except urllib.error.HTTPError as error:
            return error.code

    def inventory():
        return sql(f"USE {database}; SELECT on_hand,reserved FROM inventory WHERE sku_id='SP-AIR13-1';")

    assert advance("SHIPPING", False) == 401
    assert advance("SHIPPED") == 409
    before = inventory()
    assert advance("SHIPPING")["status"] == "SHIPPING" and inventory() == before
    sql(f"USE {database}; UPDATE inventory SET reserved=0 WHERE sku_id='SP-AIR13-2';")
    assert advance("SHIPPED") == 409
    assert inventory() == before and status(order) == "SHIPPING"
    sql(f"USE {database}; UPDATE inventory SET reserved=1 WHERE sku_id='SP-AIR13-2';")
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(advance, ["SHIPPED"] * 6))
    assert len({r["trackingNo"] for r in results}) == 1 and results[0]["trackingNo"]
    assert list(map(int, inventory().split())) == [int(n)-1 for n in before.split()]
    for stage in ["IN_TRANSIT", "DELIVERED", "COMPLETED"]:
        assert advance(stage)["status"] == stage
    assert advance("SHIPPED")["status"] == "COMPLETED"
    final = next(o for o in call("orders") if o["orderId"] == order)
    assert len(final["events"]) == 5 and final["trackingNo"] == results[0]["trackingNo"]
    print("PASS 发货权限、跳步拦截、整单回滚、并发出库、顾客物流轨迹", flush=True)


def review(order):
    return call(f"orders/{order}/payment-records?verify=true")


def check_inquiry(db):
    """仅在隔离测试库模拟渠道错记，不能通过正常商品支付接口制造二次扣款。"""
    order, failed = pay("DECLINE")
    wait_for(lambda: status(order) == "PENDING_PAYMENT")
    endpoint = "orders/" + order
    payment = call(endpoint + "/payments", {"requestId": str(uuid.uuid4()), "scenario": "SUCCESS"})
    wait_for(lambda: status(order) == "PAID")
    normal = review(order)
    assert normal["attempts"] == 2 and normal["failed"] == 1 and normal["verdict"] == "SINGLE"
    assert normal["ticket"] is None and normal["grossFen"] == normal["dueFen"]
    assert call(endpoint + "/payment-records")["verdict"] == "LOCAL"
    with sqlite3.connect(db) as conn:
        assert conn.execute("UPDATE payment SET status='SUCCESS',transactionId=? WHERE paymentId=? AND orderId=?",
                            (str(uuid.uuid4()),failed,order)).rowcount == 1
    report = review(order)
    assert report["verdict"] == "EXCESS" and report["charges"] == 2 and report["recorded"] == 1
    assert report["excessFen"] == report["dueFen"] and report["grossFen"] == 2 * report["dueFen"]
    assert payment not in str(report) and failed not in str(report) and status(order) == "PAID"
    assert not [r for r in call("refunds") if r["orderId"] == order]
    with ThreadPoolExecutor(4) as pool:
        created = list(pool.map(lambda _: call(endpoint + "/payment-inquiry", {}), range(4)))
    ticket = created[0]
    assert all(t == ticket for t in created) and review(order)["ticket"] == ticket
    path = "payment-inquiries"
    rows = staff(path, admin_token)
    assert len(rows) == 1 and json.loads(rows[0]["snapshot"])["verdict"] == "EXCESS"
    reply = {"text":"已核对两笔流水，请保留凭证。"}
    target = path + "/" + ticket["ticketId"]
    staff(target, admin_token, reply, "PUT")
    staff(target, admin_token, reply, "PUT", expected=409)
    assert review(order)["ticket"]["reply"] == reply["text"]
    assert call(endpoint + "/payment-inquiry", {})["ticketId"] == ticket["ticketId"]
    assert status(order) == "PAID" and not [r for r in call("refunds") if r["orderId"] == order]
    print("PASS 支付重试、两笔渠道交易、超额识别、并发同一工单、客服回复、不改履约或退款",flush=True)


def check_refunds(completed, dropped, db):
    def admin(path, auth=True):
        headers = {"Authorization": "Bearer " + admin_token} if auth else {}
        req = urllib.request.Request(server + "/api/admin/" + path, headers=headers, method="PUT")
        try:
            with urllib.request.urlopen(req, timeout=5) as result:
                return json.load(result)["data"]
        except urllib.error.HTTPError as e:
            return e.code

    def apply(order, body):
        try:
            return call("refunds/" + order, body)
        except urllib.error.HTTPError as e:
            return e.code

    def draft(**values):
        return dict(requestId=str(uuid.uuid4()), reason="测试退货", **values)

    def inventory():
        return list(map(int, sql(f"USE {database}; SELECT on_hand,reserved FROM inventory WHERE sku_id='SP-AIR13-1'").split()))

    def check_receipt(rid):
        row = next(r for r in call("refunds") if r["refundId"] == rid)
        if row["status"] != "REFUNDED":
            return False
        with sqlite3.connect(db) as conn:
            assert conn.execute("SELECT receipt,amountFen FROM refund WHERE refundId=?", (rid,)).fetchall() == [
                (row["receipt"], row["amountFen"])]
        return True

    def options(order):
        return call(f"refunds/{order}/options")

    path = "refunds/" + dropped + "/"
    initial = options(dropped)
    assert initial["mode"] == "WHOLE" and initial["wholeFen"] == initial["items"][0]["unitFen"]
    assert options(dropped) == initial and not call("refunds")
    body = draft()
    other = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    def outsider(url, data):
        req = urllib.request.Request(base + url, json.dumps(data).encode(), {"Content-Type":"application/json"})
        try:
            return other.open(req).status
        except urllib.error.HTTPError as e:
            return e.code
    assert outsider(path[:-1], body) == 401
    assert outsider("account/register", {"username":"other_buyer","password":secrets.token_hex(12)}) == 200
    assert outsider(path[:-1], body) == 404
    try:
        other.open(base + path + "options")
        raise AssertionError("跨账号获取售后试算")
    except urllib.error.HTTPError as e:
        assert e.code == 404
    try:
        other.open(base + "orders/" + dropped + "/payment-records?verify=true")
        raise AssertionError("跨账号查询扣款")
    except urllib.error.HTTPError as e:
        assert e.code == 404
    assert outsider("orders/" + dropped + "/payment-inquiry", {}) == 404
    start, reserved = inventory()
    rejected = apply(dropped, body)["refundId"]
    assert review(dropped)["pendingRefundFen"] == initial["wholeFen"]
    assert options(dropped)["mode"] == "NONE"
    assert admin(path + rejected + "/APPROVE", False) == 401
    assert admin("shipments/" + dropped + "/SHIPPING") == 409
    assert admin(path + rejected + "/REJECT")["status"] == "REJECTED"
    assert status(dropped) == "PAID" and apply(dropped, body)["status"] == "REJECTED"
    assert options(dropped) == initial
    body = draft(amountFen=1)
    with ThreadPoolExecutor(4) as pool:
        cases = list(pool.map(lambda _: apply(dropped, body), range(4)))
    rid = cases[0]["refundId"]
    assert all(r["refundId"] == rid for r in cases) and cases[0]["amountFen"] > 1
    assert apply(dropped, draft()) == 409 and apply(dropped, dict(body, reason="其他")) == 409
    assert admin(path + rid + "/APPROVE")["status"] == "REFUNDING"
    assert admin(path + rid + "/REJECT") == 409
    wait_for(lambda: check_receipt(rid))
    assert status(dropped) == "REFUNDED" and inventory() == [start, reserved-1]
    assert admin(path + rid + "/APPROVE")["status"] == "REFUNDED"
    assert json.load(other.open(base + "refunds"))["data"] == []
    print("PASS 账号隔离、重复申请、驳回恢复、平台退款响应丢失后核对回执及释放预占", flush=True)

    assert apply(completed, draft(skuId="SP-AIR13-1", quantity=2)) == 409
    assert apply(completed, draft(skuId="FAKE", quantity=1)) == 409
    for sku in ["SP-AIR13-1", "SP-AIR13-2"]:
        before = options(completed)
        assert before["mode"] == "RETURN"
        available = {i["skuId"]: i["returnable"] for i in before["items"]}
        assert available[sku] == 1
        if sku.endswith("-2"):
            assert available["SP-AIR13-1"] == 0
        item = draft(skuId=sku, quantity=1)
        rid = apply(completed, item)["refundId"]
        blocked = next(i for i in options(completed)["items"] if i["skuId"] == sku)
        assert blocked["processing"] and blocked["returnable"] == 0
        path = "refunds/" + completed + "/" + rid + "/"
        assert admin(path + "RECEIVE") == 409
        assert admin(path + "APPROVE")["status"] == "WAIT_RETURN"
        assert outsider(path + "return", {}) == 404
        assert call(path + "return", {})["returnNo"] == call(path + "return", {})["returnNo"]
        with ThreadPoolExecutor(5) as pool:
            assert all(r["status"] in ("REFUNDING","REFUNDED") for r in pool.map(admin, [path+"RECEIVE"]*5))
        wait_for(lambda: check_receipt(rid))
        assert status(completed) == ("COMPLETED" if sku.endswith("-1") else "REFUNDED")
        assert apply(completed, draft(skuId=sku, quantity=1)) == 409
    assert review(completed)["refundedFen"] == review(completed)["dueFen"]
    assert options(completed)["mode"] == "NONE"
    print("PASS 售后试算、越权拒绝、审核占用、驳回释放和部分退款余额", flush=True)
    assert inventory() == [start+1, reserved-1]
    print("PASS 两件商品分次退、超量拒绝、重复寄回及并发验收仅回库一次", flush=True)

    race = next(o["orderId"] for o in call("orders") if o["status"] == "PAID")
    with ThreadPoolExecutor(2) as pool:
        ship = pool.submit(admin, "shipments/" + race + "/SHIPPING")
        refund = pool.submit(apply, race, draft())
    assert ((ship.result() == 409 and refund.result()["status"] == "REVIEW" and status(race) == "AFTER_SALE")
            or (refund.result() == 409 and ship.result()["status"] == status(race) == "SHIPPING"))
    print("PASS 打包与整单退款并发只能成功一个", flush=True)


def staff(path, token=None, data=None, method=None, expected=200):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(server + "/api/admin/" + path,
                                 None if data is None else json.dumps(data).encode(), headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=8) as result:
            assert expected == result.status, (path, expected, result.status)
            return json.load(result)["data"]
    except urllib.error.HTTPError as e:
        assert expected == e.code, (path, expected, e.code)


def check_exchange():
    """临时 MySQL 中真实支付模拟、寄回、补发、并发重放，校验每一步库存与退款余额。"""
    from concurrent.futures import ThreadPoolExecutor
    call("account/register", {"username":"exchange_test","password":password})
    order, _ = pay("SUCCESS")
    wait_for(lambda: status(order)=="PAID")
    def login(name):
        return staff("employees/login", data={"username":name,"password":password})["token"]
    admin, warehouse = login("admin"), login("warehouse")
    for stage in ("SHIPPING","SHIPPED","IN_TRANSIT","DELIVERED","COMPLETED"):
        staff(f"shipments/{order}/{stage}", admin, method="PUT")
    path = f"refunds/{order}"
    sku = "SP-AIR13-1"
    def inventory():
        raw=sql(f"USE {database}; SELECT on_hand,reserved FROM inventory WHERE sku_id='{sku}'")
        return tuple(map(int,raw.split()))
    qty, held = inventory()
    assert qty>0 and held==0
    def apply():
        data=dict(requestId=str(uuid.uuid4()), skuId=sku, quantity=1, reason="屏幕坏点", exchange=True)
        result=call(path,data)
        assert result==call(path,data) and result["exchange"] and not result["amountFen"]
        reject(path,dict(data,exchange=False))
        return path+"/"+result["refundId"]
    def reject(url,data):
        try:
            call(url,data)
            raise AssertionError("本应拒绝")
        except urllib.error.HTTPError as e:
            assert e.code==409
    def double(operation):
        with ThreadPoolExecutor(2) as pool:
            first,second=pool.map(lambda _: operation(),range(2))
        assert first==second
        return first
    case=apply()
    staff(case+"/APPROVE",warehouse,method="PUT",expected=403)
    staff(case+"/RESHIP",admin,method="PUT",expected=409)
    sql(f"USE {database}; UPDATE inventory SET on_hand=0 WHERE sku_id='{sku}'")
    staff(case+"/APPROVE",admin,method="PUT",expected=409)
    sql(f"USE {database}; UPDATE inventory SET on_hand={qty} WHERE sku_id='{sku}'")
    double(lambda:staff(case+"/APPROVE",admin,method="PUT"))
    assert inventory()==(qty,1)
    double(lambda:call(case+"/withdraw",{}))
    assert inventory()==(qty,0)
    print("PASS 角色隔离、缺货回滚、双审核和撤销释放")
    case=apply()
    reject(path,dict(requestId=str(uuid.uuid4()), skuId=sku,quantity=1,reason="重复退货"))
    staff(case+"/APPROVE",admin,method="PUT")
    reject(case+"/confirm",{})
    double(lambda:call(case+"/return",{}))
    reject(case+"/withdraw",{})
    double(lambda:staff(case+"/RECEIVE",warehouse,method="PUT"))
    assert inventory()==(qty,1)
    sent=double(lambda:staff(case+"/RESHIP",warehouse,method="PUT"))
    assert sent["replacementNo"].startswith("EX-") and inventory()==(qty-1,0)
    assert double(lambda:call(case+"/confirm",{}))["status"]=="EXCHANGED"
    item=call(path+"/options")["items"][0]
    assert item["returnable"]==1 and item["exchangeable"]==0
    assert status(order)=="COMPLETED"
    assert sql(f"USE {database}; SELECT COUNT(*) FROM refund_case WHERE receipt IS NOT NULL OR status='REFUNDING'")=="0"
    print("PASS 退换互斥、旧件隔离、并发补发与签收、无资金流动、保留原退款资格")


def check_staff():
    def login(name):
        return staff("employees/login", data={"username":name, "password":password})["token"]

    admin = login("admin")
    staff("employees", password, expected=401)
    staff("employees/login", data={"username":"admin","password":"wrong"}, expected=401)
    staff("employees", admin, {"username":"test_staff","password":password,"role":"OPERATOR"})
    emp = next(e for e in staff("employees", admin) if e["username"] == "test_staff")
    path = "employees/" + str(emp["id"])
    op = login("test_staff")
    staff("price/list", op)
    staff("employees", op, expected=403)
    staff("employees", op, {"username":"intruder","password":password,"role":"ADMIN"}, expected=403)
    staff("shipments", op, expected=403)
    staff(path, admin, {"role":"SUPPORT","enabled":True}, "PUT")
    staff("price/list", op, expected=401)
    support = login("test_staff")
    warehouse = login("warehouse")
    staff("shipments", warehouse)
    staff("price/list", support, expected=403)
    refund = "refunds/" + str(uuid.uuid4()) + "/" + str(uuid.uuid4()) + "/"
    staff(refund + "RECEIVE", support, method="PUT", expected=403)
    staff(refund + "APPROVE", warehouse, method="PUT", expected=403)
    staff("employees/logout", warehouse, {})
    staff("shipments", warehouse, expected=401)
    new_password = secrets.token_hex(3)
    staff("employees", admin, {"username":"short_staff","password":new_password[:5],"role":"SUPPORT"}, expected=400)
    staff("employees", admin, {"username":"short_staff","password":new_password,"role":"SUPPORT"})
    staff("employees/password", support, {"current":password,"next":new_password[:5]}, "PUT", expected=400)
    staff("employees/password", support, {"current":"wrong","next":new_password}, "PUT", expected=400)
    staff("employees/password", support, {"current":password,"next":new_password}, "PUT")
    staff("refunds", support, expected=401)
    staff("employees/login", data={"username":"test_staff","password":password}, expected=401)
    support = staff("employees/login", data={"username":"test_staff","password":new_password})["token"]
    staff("refunds", support)
    staff(path, admin, {"role":"SUPPORT","enabled":False}, "PUT")
    staff("refunds", support, expected=401)
    staff("employees/login", data={"username":"test_staff","password":new_password}, expected=401)
    print("PASS 员工登录、改密撤销、岗位隔离、调岗、停用、退出撤销及拒绝旧口令", flush=True)
    return admin


def assisted_journey(folder, launch):
    """仅操作临时库。真实模型走现有配置，浏览器断言同时核对数据库副作用。"""
    agent_port = port()
    def start_agent(store):
        code = ("import uvicorn; from pathlib import Path; from app.api import chat as chat_api; from app.main import app; "
                f"chat_api.sessions=chat_api.ChatSessions(Path({str(folder / 'chat.db')!r})); "
                f"uvicorn.run(app,host='127.0.0.1',port={agent_port})")
        return launch(["agent/.venv/bin/python","-c",code], {"PYTHONPATH":str(ROOT/"agent"), "SALEGENT_STORE_URL":store, "SALEGENT_BOUNDED_CATALOG":"true"},
                      "http://127.0.0.1:"+agent_port+"/health")
    buyer_pass = secrets.token_hex(12)
    call("account/register", {"username":"journey_buyer","password":buyer_pass})
    order, _ = pay("SUCCESS")
    wait_for(lambda: status(order)=="PAID")
    token = staff("employees/login",data={"username":"admin","password":password})["token"]
    for stage in ("SHIPPING","SHIPPED","IN_TRANSIT","DELIVERED","COMPLETED"):
        assert staff(f"shipments/{order}/{stage}",token,method="PUT")["status"] == stage
    snapshot_sql = f"USE {database}; SELECT sku_id,on_hand,reserved FROM inventory ORDER BY sku_id"
    before = sql(snapshot_sql)
    if os.getenv("SALEGENT_READ_BATCH")=="1":
        from check_read_batch import read_proxy, check
        with read_proxy(server) as (proxy,state):
            proc = start_agent(proxy)
            def restart():
                stop(proc)
                start_agent(proxy)
            check(client,agent_port,order,state,restart)
        assert sql(snapshot_sql)==before and not call("cart")["items"]
        assert not call("refunds") and len(call("orders"))==1 and status(order)=="COMPLETED"
        return
    start_agent(server)
    memory = os.getenv("SALEGENT_MEMORY_TEST") == "1"
    subprocess.run(["node","scripts/browser/check-memory.cjs" if memory else "scripts/browser/check-journey.cjs"], check=True,
                   env={**os.environ, "REMOTE":server, "AGPORT":agent_port, "TEST_PASS":buyer_pass, "TEMP_STAFF":token})
    assert sql(snapshot_sql) == before and not call("cart")["items"]
    assert not call("refunds") and status(order)=="COMPLETED"
    rows = call("orders")
    if memory:
        assert len(rows) == 1
        return
    assert len(rows) == 2 and len([r for r in rows if r["status"]=="CLOSED" and r["closeReason"]=="CUSTOMER"]) == 1
    print("PASS 原订单仍为完成、未产生退款、仅一笔新订单且由用户确认取消")


def exercise(folder, log):
    global admin_token
    if os.getenv("SALEGENT_JAVA_IT") == "1":
        # 让集成测试也使用一次性库，不依赖开发商城的现有账号、库存、价格。
        subprocess.run(["scripts/maven","-q","-Dtest=ProductControllerTest,PriceAdminIT,ListingAdminIT,ProductEditIT,CustomerIT,CartIT,OrderIT,PaymentIT",
                        "-Dsurefire.failIfNoSpecifiedTests=false","test"],check=True,env={
            **os.environ,"SPRING_PROFILES_ACTIVE":"mysql","SALEGENT_GATEWAY_WORKER":"false",
            "SPRING_DATASOURCE_URL":f"jdbc:mysql://127.0.0.1:13306/{database}?sslMode=REQUIRED&characterEncoding=UTF-8",
            "SPRING_DATASOURCE_USERNAME":database,"SALEGENT_DB_PASSWORD":password,
            "SALEGENT_JWT_KEY":jwt,"SALEGENT_GATEWAY_KEY":secret})
        print("PASS Maven 临时 MySQL 集成测试")
        return
    processes = []
    db = folder / "bank.sqlite"
    bank_url = "http://127.0.0.1:" + gateway_port
    def launch(cmd, env, url):
        proc = subprocess.Popen(cmd, env={**os.environ, **env}, stdout=log, stderr=log)
        processes.append(proc)
        wait_for(lambda: urllib.request.urlopen(url, timeout=1).status == 200,
                 seconds=75 if os.getenv("SALEGENT_CACHE_BENCH") == "1" or os.getenv("SALEGENT_QUORUM_TEST") == "1" else 25)
        return proc

    def tracking():
        return launch(["scripts/tracking"], {
            "SPRING_DATASOURCE_URL": f"jdbc:mysql://127.0.0.1:13306/{carrier_db}?sslMode=REQUIRED",
            "SPRING_DATASOURCE_USERNAME": carrier_db, "TRACKING_DB_PASSWORD": carrier_password,
            "SALEGENT_TRACKING_KEY": carrier_key, "SERVER_PORT": carrier_port,
        }, carrier_url + "/health")

    def store(**options):
        target = options.get("SERVER_PORT", store_port)
        java = ROOT / ".tools/amazon-corretto-21.jdk/Contents/Home/bin/java"
        return launch([str(java) if java.exists() else "java", "-jar",
                       "backend/salegent-server/target/salegent-server-0.1.0.jar"], {
            "SPRING_PROFILES_ACTIVE": "mysql", "SERVER_PORT": store_port,
            "SPRING_DATASOURCE_URL": f"jdbc:mysql://127.0.0.1:13306/{database}?sslMode=REQUIRED",
            "SPRING_DATASOURCE_USERNAME": database, "SALEGENT_DB_PASSWORD": password,
            "SALEGENT_TRACKING_URL": carrier_url, "SALEGENT_TRACKING_KEY": carrier_key,
            "SALEGENT_TRACKING_INTERVAL_MS": "350",
            "SALEGENT_JWT_KEY": jwt, "SALEGENT_GATEWAY_KEY": secret, "SALEGENT_GATEWAY_URL": bank_url, **options,
        }, f"http://127.0.0.1:{target}/api/user/account/me")

    def bank():
        return launch(["scripts/gateway"], {"GATEWAY_DB": str(db), "GATEWAY_PORT": gateway_port,
                      "GATEWAY_CALLBACK": server + "/api/payment/notify"}, bank_url + "/health")

    def rows(payment):
        with sqlite3.connect(db) as conn:
            return conn.execute("SELECT status,remaining FROM payment WHERE paymentId=?", (payment,)).fetchall()

    try:
        if os.getenv("SALEGENT_CACHE_BENCH") == "1":
            from bench_cache import run
            return run(database, sql, store, port)
        if os.getenv("SALEGENT_QUORUM_TEST") == "1":
            from check_quorum import exercise as quorum
            return quorum(store, stop, bank, database, sql, call, pay, status)
        carrier = tracking()
        if os.getenv("SALEGENT_MIDDLEWARE_TEST") == "1":
            if os.getenv("SALEGENT_TAKEOVER_TEST") == "1":
                from check_takeover import exercise as takeover
                return takeover(store, stop, bank, database, sql, call, pay, status, wait_for, port)
            from check_middleware import exercise_infra
            return exercise_infra(store, stop, bank, database, sql, call, pay, status, wait_for, base)
        app = store()
        if os.getenv("SALEGENT_SHORTLIST_TEST") == "1":
            from bench_catalog import check_shortlist
            return check_shortlist(database, sql, server)
        if os.getenv("SALEGENT_CATALOG_TEST") == "1":
            from bench_catalog import measure
            return measure(database, sql, call, base)
        if os.getenv("SALEGENT_EXCHANGE_TEST") == "1":
            bank()
            return check_exchange()
        if os.getenv("SALEGENT_TRACKING_TEST") == "1":
            return check_tracking(app, carrier, store, tracking, bank)
        if os.getenv("SALEGENT_KNOWLEDGE_TEST") == "1":
            # 将浏览器和知识服务的员工鉴权统一指向本次演练的 Java 商城。
            call("account/register", {"username": "kb_buyer", "password": secrets.token_hex(12)})
            call("cart/SP-AIR13-1", {})
            draft = call("orders/preview", {})
            order = call("orders/confirm/" + draft["proposalId"], {})
            token = next(c.value for c in cookies if c.name == "SALEGENT_ACCESS")
            return subprocess.run(["agent/.venv/bin/python", "scripts/checks/check-knowledge.py"], check=True,
                                  input=json.dumps([token, order["orderId"]]), text=True,
                                  env=dict(os.environ, SALEGENT_STORE_URL=server, SALEGENT_TEST_STAFF_PASS=password))
        if any(os.getenv(key) == "1" for key in ("SALEGENT_JOURNEY","SALEGENT_READ_BATCH","SALEGENT_MEMORY_TEST")):
            bank()
            return assisted_journey(folder, launch)
        admin_token = check_staff()
        call("account/register", {"username": "gateway_test", "password": secrets.token_hex(12)})
        try:
            client.open(server + "/api/payment/notify", b"forged")
            raise AssertionError("伪造通知未被拒绝")
        except urllib.error.HTTPError as e:
            assert e.code == 401
        order, payment = pay("SUCCESS")
        time.sleep(2)
        assert status(order) == "PAYMENT_VERIFYING"
        assert review(order)["verdict"] == "UNAVAILABLE"
        gateway = bank()
        wait_for(lambda: status(order) == "PAID")
        assert rows(payment)[0][0] == "SUCCESS"
        print("PASS 网关离线，恢复后投递，伪造通知被拒绝", flush=True)
        order, payment = pay("DROP_RESPONSE")
        dropped = order
        wait_for(lambda: status(order) == "PAID")
        assert len(rows(payment)) == 1
        print("PASS 受理后响应中断，只有一笔平台流水", flush=True)
        order, payment = pay("DELAYED")
        wait_for(lambda: bool(rows(payment)))
        stop(app)
        wait_for(lambda: rows(payment) == [("SUCCESS", 1)])
        app = store()
        wait_for(lambda: status(order) == "PAID" and rows(payment) == [("SUCCESS", 0)])
        print("PASS 商城停机期间网关独立结算，重启后恢复", flush=True)
        order, payment = pay("LOST")
        wait_for(lambda: rows(payment) == [("SUCCESS", 0)])
        assert status(order) == "PAYMENT_VERIFYING"
        wait_for(lambda: status(order) == "PAID")
        print("PASS 通知丢失，主动查单补记", flush=True)
        call("cart/SP-AIR13-2", {})
        order, payment = pay("DUPLICATE")
        wait_for(lambda: status(order) == "PAID" and rows(payment) == [("SUCCESS", 0)])
        assert len(call("orders")) == 5
        assert review(order)["verdict"] == "SINGLE" and review(order)["charges"] == 1
        check_shipping(order)
        check_refunds(order, dropped, db)
        check_inquiry(db)
        print("PASS 重复通知，重复请求不重复收款", flush=True)
    finally:
        for proc in processes:
            stop(proc)


if __name__ == "__main__":
    store_port, gateway_port, carrier_port = port(), port(), port()
    carrier_url = "http://127.0.0.1:" + carrier_port
    server = "http://127.0.0.1:" + store_port
    base = server + "/api/user/"
    jwt = Path(".tools/db/jwt-key").read_text().strip()
    secret = Path(".tools/db/gateway-key").read_text().strip()
    sql(f"CREATE DATABASE {database} CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;")
    try:
        sql(f"CREATE USER '{database}'@'127.0.0.1' IDENTIFIED BY '{password}';")
        sql(f"GRANT SELECT,INSERT,UPDATE,DELETE ON {database}.* TO '{database}'@'127.0.0.1';")
        sql(f"CREATE DATABASE {carrier_db}; CREATE USER '{carrier_db}'@'127.0.0.1' IDENTIFIED BY '{carrier_password}';")
        sql(f"USE {carrier_db}; " + Path("backend/salegent-tracking/schema.sql").read_text())
        sql(f"GRANT SELECT,INSERT,UPDATE ON {carrier_db}.carrier_track TO '{carrier_db}'@'127.0.0.1';")
        for file in sorted(Path("backend/sql").glob("*.sql")):
            sql(f"USE {database};\n" + file.read_text())
            if file.name == "001_catalog.sql":
                sql(f"USE {database};\n" + subprocess.check_output(["python3","scripts/data/seed_catalog.py"],text=True))
        for name in ("admin", "warehouse"):
            sql(f"USE {database}; " + seed(name, password))
        logfile = ".tools/cache-lab/java.log" if os.getenv("SALEGENT_CACHE_BENCH") == "1" else ".tools/gateway-test.log"
        if os.getenv("SALEGENT_QUORUM_TEST") == "1":
            logfile = ".tools/quorum-test.log"
        with tempfile.TemporaryDirectory() as folder, open(logfile, "w") as log:
            exercise(Path(folder), log)
    finally:
        sql(f"DROP DATABASE IF EXISTS {carrier_db}; DROP USER IF EXISTS '{carrier_db}'@'127.0.0.1';")
        sql(f"DROP DATABASE {database}; DROP USER IF EXISTS '{database}'@'127.0.0.1';")
