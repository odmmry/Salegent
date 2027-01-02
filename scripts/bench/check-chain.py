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

import checkout_probe
import dispatch_probe
import group_lab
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


def match_timings(tmp):
    # Only anonymous in-window attempts. Join by sequence number before selecting the slowest 1%.
    servlet = {}
    for path in (tmp / "timing").glob("jvm*"):
        for line in path.read_text().splitlines():
            fields = line.split()
            if len(fields) >= 2 and all(x.isdigit() for x in fields[:2]):
                servlet[int(fields[0])] = int(fields[1])
    rows = []
    traces = json.loads((tmp / "timings").read_text())
    for seq, client, connect, header, *_ in traces:
        if seq in servlet and header is not None and connect is not None:
            rows.append((client, connect, header, servlet[seq]))
    # Check the 95% coverage threshold in verify_chain after writing the raw evidence.
    rows.sort(reverse=True)
    slow = rows[: (len(rows) + 99) // 100]
    labels = ["clientMs", "connectMs", "upstreamHeaderMs", "tomcatMs"]
    return {
        "attempts": len(traces),
        "matched": len(rows),
        "slowest": len(slow),
        "meanOfSlowestPercent": {
            k: round(sum(r[i] for r in slow) / len(slow), 2) if slow else None
            for i, k in enumerate(labels)
        },
    }


def run(args, tmp, stack):
    pair = args.mode == "switch"
    auto = args.mode == "auto"
    dbname = "chain_lab"
    home = Path(os.environ.get("MYSQL_HOME") or cmd("brew", "--prefix", "mysql@8.4"))
    jar = "salegent-server/target/salegent-server-0.1.0.jar"
    previous = "da75e483b84e852754d05201e774c5985e4881f7"
    if args.old or args.previous or args.reference or args.cart_baseline:
        revision = (
            previous if args.previous else "f50f36301a56187efea3520132245d6f0ef19ddc"
        )
        if args.reference:
            revision = "0e5b3aae852856c8e54dabd92dd615d3fadddccf"
        if args.cart_baseline:
            revision = dispatch_probe.BASELINE
        data = sp.check_output(["git", "archive", revision, "backend"])
        sp.run(["tar", "xf", "-", "-C", tmp], input=data, check=True)
    else:
        shutil.copytree(
            "backend", tmp / "backend", ignore=shutil.ignore_patterns("target")
        )
    back = tmp / "backend"
    if args.partition:
        checkout_probe.instrument(back)
    if args.dispatch:
        shutil.copyfile(
            Path(__file__).with_name("DispatchProbe.java"),
            back / "salegent-server/src/main/java/com/salegent/DispatchProbe.java",
        )
    if args.jit:
        shutil.copyfile(
            Path(__file__).with_name("CompilerProbe.java"),
            back / "salegent-server/src/main/java/com/salegent/CompilerProbe.java",
        )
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
            *checkout_probe.partition(image, args.partition),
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
        socks = [ctx.enter_context(socket.socket()) for i in range(9)]
        for s in socks:
            s.bind(("127.0.0.1", 0))
        dbport, second, third, *free = [s.getsockname()[1] for s in socks]
        ports, seeds = free[:3], [f"127.0.0.1:{port}" for port in free[3:]]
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
        "SET SESSION sql_log_bin=0;\nALTER USER 'root'@'localhost' IDENTIFIED BY '"
        + rootpwd
        + "';\n"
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

    if not auto:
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

    if auto:
        members = [tmp, tmp / "member2", tmp / "member3"]
        sqlports = [dbport, second, third]

        def startmember(i, options):
            folder = members[i]
            args0 = [
                home / "bin/mysqld",
                "--no-defaults",
                f"--basedir={home}",
                f"--datadir={folder}/data",
                f"--log-error={folder}/mysql.log",
            ]
            if i:
                folder.mkdir()
                sp.run(args0 + ["--initialize-insecure"], check=True)
            return launch(
                args0
                + options
                + [
                    "--bind-address=127.0.0.1",
                    f"--port={sqlports[i]}",
                    "--skip-name-resolve",
                    f"--socket={folder}/db.sock",
                    f"--pid-file={folder}/mysql.pid",
                    "--mysqlx=OFF",
                    "--secure-file-priv=NULL",
                    "--innodb-flush-log-at-trx-commit=1",
                    f"--init-file={tmp}/init",
                ],
                f"member{i}.log",
            )

        def member(i, q):
            try:
                return query(members[i], q, False)
            except sp.CalledProcessError as err:
                if q == "START GROUP_REPLICATION" or q.startswith("CHANGE REPLICATION"):
                    log(re.sub(r"[a-f0-9]{25,}", "MASK", err.stderr[:200]))
                raise

        try:
            group = group_lab.configure(
                startmember, member, until, seeds, fast=args.fast_election
            )
        except Exception:
            for folder in members:
                if (folder / "mysql.log").exists():
                    for line in (folder / "mysql.log").read_text().splitlines()[-8:]:
                        if "password" not in line.lower() and (
                            "ERROR" in line or "Warning" in line
                        ):
                            log(line[:195])
            raise
        db = group[0]
        route = stack.enter_context(
            group_lab.endpoint(sqlports, member, fast=args.wait_writer)
        )
        log("group online")
    until(lambda: sql("SELECT 1", False) == "1")
    if pair:
        replica_lab.configure(
            tmp, home, dbport, second, master, follower, launch, until
        )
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
    hosts = f"127.0.0.1:{route if auto else dbport}"
    if pair:
        replica_lab.barrier(master, follower)
        hosts += f",127.0.0.1:{second}"
    jdk = Path(
        os.environ.get(
            "JAVA_HOME", root / ".tools/amazon-corretto-21.jdk/Contents/Home"
        )
    )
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
            [
                jdk / "bin/java",
                "-XX:ActiveProcessorCount=4",
                "-Xmx384m",
                *(["-XX:TieredStopAtLevel=1"] if args.jit == "c1" else []),
                "-jar",
                back / jar,
                *(
                    [f"--salegent.rabbit.recovery-size={args.recovery_size}"]
                    if args.partition and not args.reference
                    else []
                ),
            ],
            f"{i}.log",
            env=dict(
                env,
                SERVER_PORT=str(port),
                SERVER_TOMCAT_ACCESSLOG_ENABLED="true",
                SERVER_TOMCAT_ACCESSLOG_DIRECTORY=str(tmp / "timing"),
                SERVER_TOMCAT_ACCESSLOG_PREFIX=f"jvm{i}",
                SERVER_TOMCAT_ACCESSLOG_PATTERN="%{X-Chain-Seq}i %{ms}T"
                + (" %{poolCount}r %{poolNanos}r" if args.partition else "")
                + (" %{dispatchNs}r %{statements}r" if args.dispatch else ""),
                SERVER_TOMCAT_ACCESSLOG_ROTATE="false",
            ),
        )
        for i, port in enumerate(ports)
    ]
    log("starting three stores")
    for i, port in enumerate(ports):
        until(
            lambda i=i, port=port: (
                "expiry_queue connected" in (tmp / f"{i}.log").read_text()
                and urlopen(
                    f"http://127.0.0.1:{port}/api/user/product/schema", timeout=3
                ).status
                == 200
            )
        )
    config = (
        cmd("git", "show", previous + ":infra/stack/default.conf")
        if args.previous
        else (root / "infra/stack/default.conf").read_text()
    ).replace(
        "server store:18080 resolve max_fails=1 fail_timeout=4s;",
        "\n".join(
            f"server host.docker.internal:{port} resolve max_fails=1 fail_timeout=4s;"
            for port in ports
        ),
    )
    config = config.replace(
        "    listen 80;",
        "    listen 80;\n    access_log off;\n    add_header X-Chain-Node $upstream_addr always;\n    add_header X-Chain-Header $upstream_header_time always;\n    add_header X-Chain-Connect $upstream_connect_time always;",
    )
    if args.dispatch:
        config = config.replace(
            "    access_log off;",
            "    access_log off;\n    add_header X-Chain-Proxy $request_time always;",
        )
    (tmp / "default.conf").write_text(config)
    gateway, wp = docker(
        "nginx:alpine",
        80,
        ["-v", str(tmp / "default.conf") + ":/etc/nginx/conf.d/default.conf:ro"],
        {},
    )
    until(
        lambda: (
            urlopen(
                "http://127.0.0.1:" + wp + "/api/user/product/schema", timeout=4
            ).status
            == 200
        )
    )
    io = tmp
    driver = ["node", "scripts/bench/chain.cjs", tmp, wp]
    if args.partition:
        io, driver = checkout_probe.driver(tmp, stack, net, gateway, mq, redis)
    load = launch(
        [
            *driver,
            str(args.width),
            str(args.seconds),
            args.mode,
            str(args.rate),
            *(["dispatch"] if args.dispatch else []),
        ],
        "driver.log",
    )
    until(lambda: load.poll() is not None or (io / "start").exists(), 300)
    if not (io / "start").exists():
        log((tmp / "driver.log").read_text()[-550:])
        raise RuntimeError("registration failed")
    if args.partition:
        start = clock()
        epoch_ms = round(time.time() * 1000)
        (io / "go").touch()
        while not (io / "ack").exists():
            if clock() - start > 5:
                raise TimeoutError("driver clock sync")
            time.sleep(0.001)
        sync = round((clock() - start) * 1000, 3)
    else:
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
        if auto and t >= 20 and not fault:
            assert group_lab.writer(member) == 0
            fault["fastElection"] = args.fast_election
            fault["waitWriter"] = args.wait_writer
            fault["memberExpelSeconds"] = int(
                member(0, "SELECT @@GLOBAL.group_replication_member_expel_timeout")
            )
            fault["beforeKillOrders"] = int(sql("SELECT COUNT(*) FROM sale_order"))
            fault["kill"] = now()
            db.kill()
            assert db.wait(timeout=10) == -9
            fault["stopped"] = now()
            until(lambda: group_lab.writer(member) in (1, 2), seconds=40)
            i = group_lab.writer(member)
            assert i in (1, 2)
            primary = members[i]
            fault.update(elected=now(), newServer=i + 1)
            fault["atElectionOrders"] = int(sql("SELECT COUNT(*) FROM sale_order"))
            log("elected", fault)
        if pair and t >= 20 and not fault:
            fault["start"] = now()
            replica_lab.promote(db, master, follower, fault, now)
            primary = tmp / "follower"
            log("switched", fault)
        if args.mode == "pause" and t >= 60 and not fault:
            fault["pause"] = now()
            cmd("docker", "pause", mq)
            fault["paused"] = now()
            log("paused", fault)
        if args.mode == "pause" and fault and "resumed" not in fault and t >= 95:
            fault["resume"] = now()
            cmd("docker", "unpause", mq)
            fault["resumed"] = now()
            log("resumed", fault)
        if args.mode in ("mq", "db") and t >= 20 and not fault:
            fault["kill"] = t
            if args.mode == "mq":
                cmd("docker", "kill", mq)
            else:
                assert db.poll() is None
                db.kill()
                db.wait()
            log("killed", args.mode, t)
        if (
            args.mode in ("mq", "db")
            and fault
            and "restart" not in fault
            and t >= 20 + (12 if args.mode == "mq" else 5)
        ):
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
            if auto and "elected" in fault and count > fault["atElectionOrders"]:
                fault.setdefault("writesObserved", now())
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
            if args.partition:
                records[-1].update(checkout_probe.snapshot(sql))
            log(t, count, pending, done, due, age)
            if load.poll() == 0 and (count == done or t > args.seconds + args.drain):
                break
        time.sleep(0.1)
    if auto:
        completed = json.loads((tmp / "completed").read_text())
        # Client performance.now starts just after the file handshake. Leave a small clock margin.
        fresh = [
            (end, begin)
            for begin, end in completed
            if begin > 1000 * fault["elected"] + 50
        ]
        end, begin = min(fresh)
        fault.update(
            freshStart=round(begin / 1000, 3), freshConfirmed=round(end / 1000, 3)
        )
        assert db.poll() == -9 and group_lab.writer(member) == i
        replica = 3 - i
        replica_lab.barrier(lambda q: member(i, q), lambda q: member(replica, q))
        fault["replicaOrders"] = int(
            query(
                members[replica],
                "SELECT COUNT(*) FROM sale_order WHERE status='CLOSED'",
                True,
            )
        )
        fault["comparedRows"] = {}
        for table, statement in {
            "orders": "SELECT * FROM sale_order ORDER BY order_id",
            "proposals": "SELECT * FROM checkout_proposal ORDER BY proposal_id",
            "outbox": "SELECT * FROM expiry_outbox ORDER BY order_id",
            "inventory": "SELECT * FROM inventory ORDER BY sku_id",
            "receipts": "SELECT customer_id,HEX(request_id),sku_id,expected_unit_fen,expected_content_version,replayed,created_at FROM cart_add_receipt ORDER BY customer_id,request_id",
            "cart": "SELECT * FROM cart_item ORDER BY customer_id,sku_id",
        }.items():
            expected = sql(statement)
            assert expected == query(members[replica], statement, True), table
            fault["comparedRows"][table] = len(expected.splitlines())
        fault["online"] = int(
            sql(
                "SELECT COUNT(*) FROM performance_schema.replication_group_members WHERE MEMBER_STATE='ONLINE'"
            )
        )
    if args.partition:
        for file in ("client", "orders", "timings", "slots"):
            shutil.copyfile(io / file, tmp / file)
    result = json.loads((tmp / "client").read_text())
    if args.partition:
        result["probe"] = checkout_probe.report(tmp, sync, result)
    if args.dispatch:
        result["dispatch"] = dispatch_probe.report(tmp, result, sql, args.cart_baseline)
    result["tail"] = match_timings(tmp)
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
    receipts = lines(
        "SELECT customer_id,BIN_TO_UUID(request_id),sku_id FROM cart_add_receipt"
    )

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
    state["handledWithoutPublishConfirm"] = int(
        sql("""SELECT COUNT(*) FROM expiry_outbox
        JOIN sale_order USING(order_id) WHERE published_at IS NULL AND handled_at>=deadline+5""")
    )
    delays = sorted(
        int(n)
        for n in sql(
            "SELECT handled_at-deadline FROM expiry_outbox JOIN sale_order USING(order_id) WHERE handled_at IS NOT NULL"
        ).splitlines()
    )
    if delays:
        state.update(
            lagHistogram=dict(collections.Counter(delays)),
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
    if args.jit:
        result["compiler"] = dispatch_probe.compiler(tmp, epoch_ms, args.jit)
    handlers = {
        k: logs.count("expiry_queue " + k)
        for k in [
            "processed",
            "recovered",
            "recovery_failed",
            "parked",
            "batch_fallback",
            "db_requeue",
            "early_requeue",
            "settlement_failed",
            "publisher_retry",
            "duplicate_or_unknown",
        ]
    }
    redisinfo = cmd(
        "docker",
        "exec",
        redis,
        "sh",
        "-c",
        'REDISCLI_AUTH="$REDIS_PASS" redis-cli INFO stats',
    )
    hits = int(
        next(
            v.split(":")[1]
            for v in redisinfo.splitlines()
            if v.startswith("keyspace_hits:")
        )
    )
    result.update(
        samples=records,
        config={
            "old": args.old,
            "reference": args.reference,
            "previous": args.previous,
            "independentRecovery": not (args.reference or args.old or args.previous),
            "traceVersion": 1,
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
        processedByBatchSize=dict(
            collections.Counter(
                re.findall(r"expiry_queue processed batch_size=([2-8])", logs)
            )
        ),
        parkedReasons=dict(
            collections.Counter(
                re.findall(r"expiry_queue parked \(([A-Za-z0-9_$]+)\)", logs)
            )
        ),
    )
    if args.partition:
        result["probe"].update(
            recoveryLimit=None if args.reference else args.recovery_size,
            observedBatches=dict(
                collections.Counter(
                    re.findall(r"expiry_queue recovered batch_size=(\d+)", logs)
                )
            ),
            fallbackReasons=dict(
                collections.Counter(
                    re.findall(
                        r"expiry_queue batch_fallback \(([A-Za-z0-9_$]+)\)", logs
                    )
                )
            ),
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
        state["open"] == state["reserved"]
        and not state["cart"]
        and not int(held)
        and not result["failed"]
    )
    # Preserve rejected experiments on stdout, then fail the command for any unmet gate.
    verify_chain.check(result)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["steady", "mq", "db", "switch", "auto", "pause"])
    ap.add_argument(
        "--fast-election",
        action="store_true",
        help="Local lab only: no additional expel wait after suspicion",
    )
    ap.add_argument(
        "--wait-writer",
        action="store_true",
        help="Coalesce and hold pending connection handshakes for up to 1.2s during elections",
    )
    version = ap.add_mutually_exclusive_group()
    version.add_argument(
        "--reference", action="store_true", help="Build archived 0e5b3aa backend"
    )
    ap.add_argument(
        "--rate",
        type=int,
        default=0,
        help="Scheduled purchases/s, zero uses closed loop",
    )
    version.add_argument("--old", action="store_true")
    version.add_argument(
        "--previous", action="store_true", help="Compare with da75e48 Java and Nginx"
    )
    ap.add_argument("--width", type=int, choices=[48, 128, 256, 512], default=512)
    ap.add_argument(
        "--seconds", type=int, choices=[20, 60, 90, 120, 180, 300], default=60
    )
    ap.add_argument("--drain", type=int, default=60)
    ap.add_argument("--pool", type=int, choices=range(3, 13), default=6)
    ap.add_argument("--threads", type=int, choices=range(8, 33), default=12)
    ap.add_argument("--recovery-size", type=int, choices=[16, 32], default=32)
    ap.add_argument(
        "--partition",
        action="store_true",
        help="Dedicated driver vCPUs in a 10-vCPU Docker lab, with pool and host telemetry",
    )
    ap.add_argument(
        "--dispatch",
        action="store_true",
        help="Include Tomcat, SQL and socket timing on disposable partitioned builds",
    )
    version.add_argument(
        "--cart-baseline",
        action="store_true",
        help="Use 1903db2 before the cart experiment",
    )
    ap.add_argument(
        "--jit",
        choices=("default", "c1"),
        help="Measure compilation for either the normal or the limited tier",
    )
    args = ap.parse_args()
    if args.jit and (not args.dispatch or args.cart_baseline):
        ap.error("jit block requires current backend and --dispatch")
    if args.cart_baseline and not args.dispatch:
        ap.error("cart baseline needs dispatch")
    if args.dispatch and (not args.partition or args.reference):
        ap.error("dispatch requires partitioned current or cart baseline")
    if args.recovery_size != 32 and (not args.partition or args.reference):
        ap.error("batch override requires partitioned current backend")
    if args.partition and (
        not args.rate
        or args.mode not in ("pause", "steady")
        or args.old
        or args.previous
    ):
        ap.error(
            "partition requires fixed-rate pause or steady with current or reference code"
        )
    if (args.fast_election or args.wait_writer) and args.mode != "auto":
        ap.error("election options need auto")
    if not 0 <= args.rate <= 1000 or (args.mode == "pause" and args.seconds < 120):
        ap.error("invalid rate or duration")
    if not __debug__ or (args.mode != "steady" and args.seconds < 60):
        ap.error("invalid test")
    with (
        tempfile.TemporaryDirectory(dir="/tmp", prefix="sgchain-") as folder,
        ExitStack() as stack,
    ):
        run(args, Path(folder), stack)
