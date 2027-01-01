"""Single-host checkout → outbox → expiry drill. Only kills processes it launched."""

import argparse
import base64
import collections
import json
import os
import re
import secrets
import shutil
import socket
import subprocess as sp
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import replica_lab
import verify_chain

root = Path(__file__).resolve().parents[2]
os.chdir(root)
clock = time.monotonic


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def cmd(*args, **kw):
    return sp.check_output(args, text=True, **kw).strip()


def until(test, seconds=65):
    deadline = clock() + seconds
    while clock() < deadline:
        try:
            if test():
                return
        except (URLError, OSError, sp.CalledProcessError, sp.TimeoutExpired):
            pass
        time.sleep(0.35)
    raise TimeoutError("lab not ready")


def run(args, tmp, stack):
    pair = args.mode == "switch"
    dbname = "chain_lab"
    home = Path(os.environ.get("MYSQL_HOME") or cmd("brew", "--prefix", "mysql@8.4"))
    jar = "salegent-server/target/salegent-server-0.1.0.jar"
    if args.old:
        data = sp.check_output(["git", "archive", "f50f36301a56187efea3520132245d6f0ef19ddc", "backend"])
        sp.run(["tar", "xf", "-", "-C", tmp], input=data, check=True)
    else:
        shutil.copytree("backend", tmp / "backend", ignore=shutil.ignore_patterns("target"))
    back = tmp / "backend"
    with (tmp / "build").open("w") as out:
        sp.run(
            [
                "scripts/maven",
                "-o",
                "-q",
                "-f",
                back / "pom.xml",
                "-pl",
                "salegent-server",
                "-am",
                "-Dmaven.test.skip=true",
                "package",
            ],
            stdout=out,
            check=True,
        )
    net = cmd("docker", "network", "create", "sgchain-" + secrets.token_hex(6))
    stack.callback(cmd, "docker", "network", "rm", net)

    def docker(image, port, params, env, command=()):
        # Keep the host port stable across an abrupt broker stop/start.
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            bind = reserved.getsockname()[1]
        cid = cmd(
            "docker",
            "run",
            "--pull=never",
            "-d",
            "--network",
            net,
            "-p",
            f"127.0.0.1:{bind}:{port}",
            *params,
            *(v for k in env for v in ["-e", k]),
            image,
            *command,
            env={**os.environ, **env},
        )
        stack.callback(cmd, "docker", "rm", "-fv", cid)
        return cid, cmd("docker", "port", cid, str(port) + "/tcp").rsplit(":", 1)[1]

    pwd = secrets.token_hex(24)
    mq, mqp = docker(
        "rabbitmq:4.2-alpine",
        5672,
        [],
        {
            "RABBITMQ_DEFAULT_USER": "salegent",
            "RABBITMQ_DEFAULT_PASS": pwd,
            "RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS": "+S 3:3",
        },
    )
    redis, rp = docker(
        "redis:7.4-alpine",
        6379,
        [],
        {"REDIS_PASS": pwd},
        ["sh", "-c", 'exec redis-server --requirepass "$REDIS_PASS" --save ""'],
    )
    with ExitStack() as ctx:
        socks = [ctx.enter_context(socket.socket()) for i in range(5)]
        for s in socks:
            s.bind(("127.0.0.1", 0))
        dbport, second, *ports = [s.getsockname()[1] for s in socks]
    base = [
        home / "bin/mysqld",
        "--no-defaults",
        "--basedir=" + str(home),
        "--datadir=" + str(tmp / "data"),
        "--log-error=" + str(tmp / "mysql.log"),
    ]
    sp.run(base + ["--initialize-insecure"], check=True)
    rootpwd = secrets.token_hex(24)
    (tmp / "client.cnf").write_text("[client]\npassword=" + rootpwd + "\n")
    (tmp / "init").write_text(
        "SET SESSION sql_log_bin=0;\nALTER USER 'root'@'localhost' IDENTIFIED BY '" + rootpwd + "';\n"
    )

    def stop(proc):
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(8)
            except sp.TimeoutExpired:
                proc.kill()
                proc.wait()

    def launch(argv, output, **kwargs):
        with (tmp / output).open("a") as out:
            p = sp.Popen(argv, stdout=out, stderr=sp.STDOUT, **kwargs)
        stack.callback(stop, p)
        return p

    def startdb(first=False):
        return launch(
            base
            + [
                "--bind-address=127.0.0.1",
                f"--port={dbport}",
                "--skip-name-resolve",
                "--socket=" + str(tmp / "db.sock"),
                "--pid-file=" + str(tmp / "mysql.pid"),
                "--mysqlx=OFF",
                *(replica_lab.flags(1) if pair else ["--skip-log-bin"]),
                "--secure-file-priv=NULL",
                "--innodb-flush-log-at-trx-commit=1",
            ]
            + (["--init-file=" + str(tmp / "init")] if first else []),
            "db.log",
        )

    db = startdb(True)
    primary = tmp

    def query(folder, q, schema):
        return cmd(
            home / "bin/mysql",
            "--defaults-file=" + str(tmp / "client.cnf"),
            "--protocol=socket",
            "--socket=" + str(folder / "db.sock"),
            "-uroot",
            "-Ns",
            "--default-character-set=utf8mb4",
            *([dbname] if schema else []),
            input=q + ";\n",
            stderr=sp.PIPE,
            timeout=30,
        )

    def sql(q, schema=True):
        return query(primary, q, schema)

    def master(q):
        return query(tmp, q, False)

    def follower(q):
        try:
            return query(tmp / "follower", q, False)
        except sp.CalledProcessError as e:
            if "CHANGE REPLICATION" in q:
                log("replica setup error", e.stderr.split(" at line")[0][:26])
            raise

    until(lambda: sql("SELECT 1", False) == "1")
    if pair:
        replica_lab.configure(tmp, home, dbport, second, master, follower, launch, until)
    sql(
        f"""CREATE DATABASE {dbname} CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;
        CREATE USER 'buyer'@'127.0.0.1' IDENTIFIED BY '{pwd}';
        GRANT SELECT,INSERT,UPDATE,DELETE ON {dbname}.* TO 'buyer'@'127.0.0.1'""",
        False,
    )
    for file in sorted((back / "sql").glob("*.sql")):
        sql(file.read_text())
        if file.name == "001_catalog.sql":
            sql(cmd(sys.executable, "scripts/data/seed_catalog.py"))
    sql("UPDATE inventory SET on_hand=1000000")
    skus = sql("SELECT sku_id FROM inventory ORDER BY sku_id")
    assert len(skus.splitlines()) == 22
    (tmp / "skus").write_text(skus)
    hosts = f"127.0.0.1:{dbport}"
    if pair:
        replica_lab.barrier(master, follower)
        hosts += f",127.0.0.1:{second}"
    jdk = Path(os.environ.get("JAVA_HOME", root / ".tools/amazon-corretto-21.jdk/Contents/Home"))
    env = dict(
        os.environ,
        SPRING_PROFILES_ACTIVE="mysql",
        SPRING_DATASOURCE_USERNAME="buyer",
        SERVER_ADDRESS="127.0.0.1",
        SALEGENT_DB_PASSWORD=pwd,
        SALEGENT_REDIS_ENABLED="true",
        SALEGENT_REDIS_PORT=rp,
        SALEGENT_REDIS_PASSWORD=pwd,
        SALEGENT_REDIS_LOCAL="false",
        SALEGENT_RABBIT_ENABLED="true",
        SALEGENT_RABBIT_PORT=mqp,
        SALEGENT_RABBIT_PASSWORD=pwd,
        SPRING_DATASOURCE_URL=f"jdbc:mysql://{hosts}/{dbname}?sslMode=REQUIRED&characterEncoding=UTF-8&connectTimeout=1500&socketTimeout=6000&failOverReadOnly=false&secondsBeforeRetrySource=3600",
        SALEGENT_JWT_KEY=base64.b64encode(secrets.token_bytes(32)).decode(),
        SALEGENT_COOKIE_SECURE="false",
        SALEGENT_GATEWAY_KEY=secrets.token_hex(32),
        SALEGENT_TRACKING_KEY=secrets.token_hex(32),
        SALEGENT_ORDER_PAYMENTSECONDS="15",
        SALEGENT_ORDER_SWEEPSTARTMS="2592000000",
        SALEGENT_TRACKING_INTERVAL_MS="2592000000",
        SALEGENT_GATEWAY_WORKER="false",
        SALEGENT_TRACKING_URL="http://127.0.0.1:1",
        SALEGENT_GATEWAY_URL="http://127.0.0.1:1",
        SPRING_DATASOURCE_HIKARI_MAXIMUMPOOLSIZE=str(args.pool),
        SPRING_DATASOURCE_HIKARI_CONNECTIONTIMEOUT="4000",
        SERVER_TOMCAT_THREADS_MAX=str(args.threads),
    )
    procs = [
        launch(
            [jdk / "bin/java", "-XX:ActiveProcessorCount=4", "-Xmx384m", "-jar", back / jar],
            f"{i}.log",
            env=dict(env, SERVER_PORT=str(port)),
        )
        for i, port in enumerate(ports)
    ]
    log("starting three stores")
    for i, port in enumerate(ports):
        until(
            lambda i=i, port=port: (
                "expiry_queue connected" in (tmp / f"{i}.log").read_text()
                and urlopen(f"http://127.0.0.1:{port}/api/user/product/schema", timeout=3).status == 200
            )
        )
    config = (
        (root / "infra/stack/default.conf")
        .read_text()
        .replace(
            "server store:18080 resolve max_fails=1 fail_timeout=4s;",
            "\n".join(
                f"server host.docker.internal:{port} resolve max_fails=1 fail_timeout=4s;" for port in ports
            ),
        )
    )
    config = config.replace(
        "    listen 80;",
        "    listen 80;\n    access_log off;\n    add_header X-Chain-Node $upstream_addr always;",
    )
    (tmp / "default.conf").write_text(config)
    _, wp = docker(
        "nginx:alpine", 80, ["-v", str(tmp / "default.conf") + ":/etc/nginx/conf.d/default.conf:ro"], {}
    )
    until(lambda: urlopen("http://127.0.0.1:" + wp + "/api/user/product/schema", timeout=4).status == 200)
    load = launch(
        ["node", "scripts/bench/chain.cjs", tmp, wp, str(args.width), str(args.seconds), args.mode],
        "driver.log",
    )
    until(lambda: load.poll() is not None or (tmp / "start").exists(), 150)
    if not (tmp / "start").exists():
        log((tmp / "driver.log").read_text()[-350:])
        raise RuntimeError("registration failed")
    start = clock() - (time.time() - int((tmp / "start").read_text()) / 1000)

    def now():
        return round(clock() - start, 3)

    log("measurement", args.mode, args.width, args.seconds)
    records = []
    fault = {}
    last = -5
    while True:
        if any(p.poll() is not None for p in procs):
            raise RuntimeError("a store stopped unexpectedly")
        t = now()
        if pair and t >= 20 and not fault:
            fault["start"] = now()
            replica_lab.promote(db, master, follower, fault, now)
            primary = tmp / "follower"
            log("switched", fault)
        if args.mode in ("mq", "db") and t >= 20 and not fault:
            fault["kill"] = t
            if args.mode == "mq":
                cmd("docker", "kill", mq)
            else:
                assert db.poll() is None
                db.kill()
                db.wait()
            log("killed", args.mode, t)
        if not pair and fault and "restart" not in fault and t >= 20 + (12 if args.mode == "mq" else 5):
            fault["restart"] = now()
            if args.mode == "mq":
                cmd("docker", "start", mq)
            else:
                db = startdb()
                until(lambda: sql("SELECT 1") == "1")
                fault["sqlReady"] = now()
            log("restart", fault)
        if load.poll() not in (None, 0):
            log((tmp / "driver.log").read_text()[-350:])
            raise RuntimeError("driver failed")
        if args.mode == "db" and fault and "sqlReady" not in fault:
            time.sleep(0.1)
            continue
        if t - last >= 3 or (load.poll() == 0 and t - last >= 1):
            t = now()
            last = t
            vals = sql("""SELECT COUNT(*),COALESCE(SUM(e.published_at IS NULL AND e.handled_at IS NULL),0),
              COUNT(e.handled_at),COALESCE(SUM(e.handled_at IS NULL AND o.deadline<=UNIX_TIMESTAMP()),0),
              COALESCE(MAX(IF(e.published_at IS NULL AND e.handled_at IS NULL,UNIX_TIMESTAMP()-o.created_at,NULL)),0)
              FROM expiry_outbox e JOIN sale_order o USING(order_id)""")
            count, pending, done, due, age = map(int, vals.split())
            records.append(
                {
                    "s": t,
                    "created": count,
                    "unpublished": pending,
                    "handled": done,
                    "due": due,
                    "oldest": age,
                }
            )
            log(t, count, pending, done, due, age)
            if load.poll() == 0 and (count == done or t > args.seconds + args.drain):
                break
        time.sleep(0.1)
    result = json.loads((tmp / "client").read_text())
    counts = {}
    for k, v in result["nodes"].items():
        dest = k.split(",")[-1].strip().split(":")[-1]
        tag = (
            "jvm" + str(1 + ports.index(int(dest)))
            if dest.isdigit() and int(dest) in ports
            else "unavailable"
        )
        counts[tag] = counts.get(tag, 0) + v
    result["nodes"] = counts
    expected = (tmp / "orders").read_text().splitlines()

    def lines(q):
        return set(sql(q).splitlines())

    orders = lines("""SELECT o.order_id,p.proposal_id,p.customer_id,p.items->>'$[0].skuId',p.total_fen
       FROM sale_order o JOIN checkout_proposal p USING(proposal_id)
       WHERE JSON_LENGTH(p.items)=1 AND p.items->>'$[0].quantity'='1'""")
    receipts = lines("SELECT customer_id,BIN_TO_UUID(request_id),sku_id FROM cart_add_receipt")

    def project(*indices):
        return {"\t".join(row.split("\t")[i] for i in indices) for row in expected}

    issues = len(orders ^ project(0, 1, 2, 4, 5)) + len(receipts ^ project(2, 3, 4))
    summary = list(
        map(
            int,
            sql("""SELECT COUNT(*),COUNT(DISTINCT o.proposal_id),COUNT(e.order_id),
       COUNT(e.published_at),COUNT(e.handled_at),SUM(o.status='CLOSED' AND o.close_reason='TIMEOUT'),
       SUM(o.status='PENDING_PAYMENT'),(SELECT SUM(reserved) FROM inventory),
       (SELECT COUNT(*) FROM cart_item),SUM(e.attempts>1)
       FROM sale_order o LEFT JOIN expiry_outbox e USING(order_id)""").split(),
        )
    )
    state = dict(
        zip(
            [
                "orders",
                "uniqueProposals",
                "outbox",
                "published",
                "handled",
                "closed",
                "open",
                "reserved",
                "cart",
                "retried",
            ],
            summary,
        )
    )
    state.update(mismatches=issues, receipts=len(receipts))
    delays = sorted(
        int(n)
        for n in sql(
            "SELECT handled_at-deadline FROM expiry_outbox JOIN sale_order USING(order_id) WHERE handled_at IS NOT NULL"
        ).splitlines()
    )
    if delays:
        state.update(
            lagP99=delays[(len(delays) * 99 - 1) // 100],
            lagMax=max(delays),
            early=sum(x < 0 for x in delays),
        )
    held = sql("""SELECT COUNT(*) FROM inventory i LEFT JOIN
       (SELECT p.items->>'$[0].skuId' AS sku,COUNT(*) n FROM sale_order o JOIN checkout_proposal p USING(proposal_id)
       WHERE o.status='PENDING_PAYMENT' GROUP BY sku) h ON h.sku=i.sku_id
       WHERE i.reserved<>IFNULL(h.n,0) OR i.on_hand<>1000000""")
    state["badSku"] = int(held)
    logs = "".join((tmp / f"{i}.log").read_text(errors="replace") for i in range(3))
    handlers = {
        k: logs.count("expiry_queue " + k)
        for k in [
            "processed",
            "recovered",
            "parked",
            "db_requeue",
            "early_requeue",
            "settlement_failed",
            "publisher_retry",
            "duplicate_or_unknown",
        ]
    }
    redisinfo = cmd("docker", "exec", redis, "sh", "-c", 'REDISCLI_AUTH="$REDIS_PASS" redis-cli INFO stats')
    hits = int(next(v.split(":")[1] for v in redisinfo.splitlines() if v.startswith("keyspace_hits:")))
    result.update(
        samples=records,
        config={
            "old": args.old,
            "mode": args.mode,
            "pool": args.pool,
            "threads": args.threads,
            "paymentSeconds": 15,
            "redisHits": hits,
            "jvms": 3,
        },
        fault=fault,
        database=state,
        handlers=handlers,
        parkedReasons=dict(collections.Counter(re.findall(r"expiry_queue parked \(([A-Za-z0-9_$]+)\)", logs))),
    )
    log(state, handlers)
    print(json.dumps(result, indent=2), flush=True)
    assert (
        not issues
        and len(expected)
        == len(receipts)
        == len(orders)
        == state["orders"]
        == state["outbox"]
        == result["withDrain"]
    )
    assert (
        state["open"] == state["reserved"] and not state["cart"] and not int(held) and not result["failed"]
    )
    # Preserve rejected experiments on stdout, then fail the command for any unmet gate.
    verify_chain.check(result)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["steady", "mq", "db", "switch"])
    ap.add_argument("--old", action="store_true")
    ap.add_argument("--width", type=int, choices=[48, 128, 256, 512], default=512)
    ap.add_argument("--seconds", type=int, choices=[20, 60, 90, 120, 180, 300], default=60)
    ap.add_argument("--drain", type=int, default=60)
    ap.add_argument("--pool", type=int, choices=range(3, 13), default=6)
    ap.add_argument("--threads", type=int, choices=range(8, 33), default=12)
    args = ap.parse_args()
    if not __debug__ or (args.mode != "steady" and args.seconds < 60):
        ap.error("invalid test")
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="sgchain-") as folder, ExitStack() as stack:
        run(args, Path(folder), stack)
