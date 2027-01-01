"""GTID barrier for the disposable primary/replica pair in check-chain.py only."""

import secrets
import subprocess as sp


def flags(number):
    return [
        "--server-id=" + str(number),
        "--gtid-mode=ON",
        "--enforce-gtid-consistency=ON",
        "--log-bin=local-bin",
        "--sync-binlog=1",
        "--relay-log=local-relay",
    ]


def configure(tmp, home, source_port, replica_port, source, read, launch, until):
    path = tmp / "follower"
    path.mkdir()
    base = [
        home / "bin/mysqld",
        "--no-defaults",
        f"--basedir={home}",
        f"--datadir={path}/data",
        f"--log-error={path}/mysql.log",
    ]
    sp.run(base + ["--initialize-insecure"], check=True)
    launch(
        base
        + flags(2)
        + [
            "--bind-address=127.0.0.1",
            f"--port={replica_port}",
            "--skip-name-resolve",
            f"--socket={path}/db.sock",
            f"--pid-file={path}/mysql.pid",
            "--mysqlx=OFF",
            f"--init-file={tmp}/init",
            "--secure-file-priv=NULL",
            "--innodb-flush-log-at-trx-commit=1",
        ],
        "follower.log",
    )
    until(lambda: read("SELECT 1") == "1")
    key = secrets.token_hex(16)
    source(
        "CREATE USER 'relay'@'127.0.0.1' IDENTIFIED BY '" + key + "' REQUIRE SSL; "
        "GRANT REPLICATION SLAVE ON *.* TO 'relay'@'127.0.0.1'"
    )
    read(f"""CHANGE REPLICATION SOURCE TO SOURCE_HOST='127.0.0.1',SOURCE_PORT={source_port},
        SOURCE_USER='relay',SOURCE_PASSWORD='{key}',SOURCE_AUTO_POSITION=1,SOURCE_SSL=1,
        SOURCE_CONNECT_RETRY=1; SET GLOBAL super_read_only=ON; START REPLICA""")
    barrier(source, read)
    assert read("SELECT @@super_read_only") == "1"


def barrier(source, read):
    gtid = source("SELECT @@GLOBAL.gtid_executed")
    assert gtid and read(f"SELECT WAIT_FOR_EXECUTED_GTID_SET('{gtid}',20)") == "0", "replica behind"
    assert read(f"SELECT GTID_SUBSET('{gtid}',@@GLOBAL.gtid_executed)") == "1"


def promote(process, source, read, fault, now):
    # Freeze commits first. Abort without promotion if replication or fencing cannot be proven.
    source("SET GLOBAL super_read_only=ON")
    assert source("SELECT @@super_read_only") == "1"
    fault["frozen"] = now()
    barrier(source, read)
    fault["caughtUp"] = now()
    assert process.poll() is None
    process.kill()
    assert process.wait(timeout=10) == -9
    fault["sourceStopped"] = now()
    read("STOP REPLICA; SET GLOBAL super_read_only=OFF; SET GLOBAL read_only=OFF")
    assert read("SELECT @@server_id,@@read_only") == "2\t0"
    fault["promoted"] = now()
