"""Disposable single-primary group. Only Group Replication can elect a new writer."""

import asyncio
import contextlib
import secrets
import subprocess as sp
import threading
import uuid

import replica_lab


def flags(i, name, seeds, expel=1):
    return replica_lab.flags(i + 1) + [
        "--report-host=127.0.0.1",
        "--plugin-load-add=group_replication.so",
        "--group-replication-start-on-boot=OFF",
        "--group-replication-single-primary-mode=ON",
        "--group-replication-consistency=BEFORE_ON_PRIMARY_FAILOVER",
        "--group-replication-group-name=" + name,
        "--group-replication-local-address=" + seeds[i],
        "--group-replication-group-seeds=" + ",".join(seeds),
        "--group-replication-ip-allowlist=127.0.0.1",
        "--group-replication-recovery-use-ssl=ON",
        f"--group-replication-member-expel-timeout={expel}",
        "--group-replication-unreachable-majority-timeout=10",
        "--group-replication-exit-state-action=OFFLINE_MODE",
        "--innodb-buffer-pool-size=128M",
    ]


def configure(start, sql, until, seeds, *, fast=False):
    expel = 0 if fast else 1
    name = str(uuid.uuid4())
    secret = secrets.token_hex(15)
    processes = []
    for i in range(3):
        processes.append(start(i, flags(i, name, seeds, expel)))
        until(lambda i=i: sql(i, "SELECT 1") == "1")
        sql(
            i,
            f"""SET SESSION sql_log_bin=0;
            CREATE USER 'recovery'@'127.0.0.1' IDENTIFIED BY '{secret}' REQUIRE SSL;
            GRANT REPLICATION SLAVE,CONNECTION_ADMIN ON *.* TO 'recovery'@'127.0.0.1';
            GRANT GROUP_REPLICATION_STREAM ON *.* TO 'recovery'@'127.0.0.1'""",
        )
        sql(
            i,
            f"CHANGE REPLICATION SOURCE TO SOURCE_USER='recovery',SOURCE_PASSWORD='{secret}' FOR CHANNEL 'group_replication_recovery'",
        )
        if i == 0:
            sql(i, "SET GLOBAL group_replication_bootstrap_group=ON")
        try:
            sql(i, "START GROUP_REPLICATION")
        finally:
            if i == 0:
                sql(i, "SET GLOBAL group_replication_bootstrap_group=OFF")
        until(
            lambda i=i: (
                sql(
                    i,
                    "SELECT COUNT(*) FROM performance_schema.replication_group_members WHERE MEMBER_STATE='ONLINE'",
                )
                == str(i + 1)
            )
        )
    assert all(
        sql(
            i,
            "SELECT COUNT(*) FROM performance_schema.replication_group_members WHERE MEMBER_STATE='ONLINE'",
        )
        == "3"
        for i in range(3)
    )
    assert all(
        sql(i, "SELECT @@GLOBAL.group_replication_member_expel_timeout") == str(expel)
        for i in range(3)
    )
    assert writer(sql) == 0
    return processes


def writer(sql):
    # A single surviving node cannot form a majority. Do not infer a role from reachability.
    for i in range(3):
        try:
            if (
                sql(
                    i,
                    """SELECT COUNT(*) FROM performance_schema.replication_group_members
                WHERE MEMBER_ID=@@server_uuid AND MEMBER_STATE='ONLINE' AND MEMBER_ROLE='PRIMARY'
                AND @@read_only=0 AND @@super_read_only=0 AND
                (SELECT COUNT(*) FROM performance_schema.replication_group_members WHERE MEMBER_STATE='ONLINE')>=2""",
                )
                == "1"
            ):
                return i
        except (sp.CalledProcessError, sp.TimeoutExpired):
            continue
    return None


@contextlib.contextmanager
def endpoint(ports, sql, *, fast=False):
    """Loopback test adapter. Resolve the writer for new connections, forward opaque JDBC/TLS."""
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()

    async def transfer(reader, sink):
        while data := await reader.read(65536):
            sink.write(data)
            await sink.drain()

    # Coalesce simultaneous pool reconnects. Only cache a negative result, never a stale primary.
    pending = None
    retry_at = 0.0

    async def resolve():
        nonlocal pending, retry_at
        if loop.time() < retry_at:
            return None
        if pending is None or pending.done():
            pending = asyncio.create_task(asyncio.to_thread(writer, sql))
        index = await asyncio.shield(pending)
        if index is None:
            retry_at = loop.time() + 0.2
        return index

    async def route(client, down):
        up = None
        jobs = []
        try:
            # Let overlapping reconnects share fresh role probes during an election.
            # Never cache a positive role or replay a transaction. Only pending TCP handshakes wait.
            deadline = loop.time() + (1.2 if fast else 0)
            i = await resolve()
            while fast and i is None and loop.time() < deadline and not client.at_eof():
                await asyncio.sleep(0.05)
                i = await resolve()
            if i is None or client.at_eof():
                return
            server, up = await asyncio.open_connection("127.0.0.1", ports[i])
            jobs = [
                asyncio.create_task(transfer(client, up)),
                asyncio.create_task(transfer(server, down)),
            ]
            await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
        except OSError:
            pass
        finally:
            for job in jobs:
                job.cancel()
            down.close()
            if up:
                up.close()
            await asyncio.gather(*jobs, return_exceptions=True)

    def run(coro):
        return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=35)

    async def finish(listener):
        listener.close()
        await listener.wait_closed()
        tasks = asyncio.all_tasks() - {asyncio.current_task()}
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await loop.shutdown_default_executor()

    try:
        listener = run(asyncio.start_server(route, "127.0.0.1", 0))
        try:
            yield listener.sockets[0].getsockname()[1]
        finally:
            run(finish(listener))
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join()
        loop.close()
