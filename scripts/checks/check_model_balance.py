"""真实 Redis、多进程、模拟模型。用输入管道精确控制竞争、探测完成和进程退出。"""
import asyncio
import os
import re
import sys

import httpx
from openai import APIStatusError

from app.infrastructure import observability as obs
from app.model.availability import ModelPaused
from app.model.redis_guard import SharedBalanceGuard
from app.session.lease import TurnLease


def refuse():
    response = httpx.Response(402, request=httpx.Request("POST", "https://test.invalid"))
    raise APIStatusError("offline", response=response, body={"code": "insufficient_balance_error"})


async def blocked(guard):
    try:
        async with guard.admission():
            raise AssertionError("冷却或探测期间仍然调用了模型")
    except ModelPaused:
        assert guard.retry_after() > 0


async def pause(guard):
    try:
        async with guard.admission():
            refuse()
    except APIStatusError:
        return
    raise AssertionError("吞掉了上游错误")


async def worker(guard):
    print("ready", flush=True)
    assert sys.stdin.readline().strip() == "start"
    try:
        async with guard.admission():
            print("probe", flush=True)
            assert sys.stdin.readline().strip() == "finish"
    except ModelPaused:
        print("blocked", flush=True)


async def race(guard, crash):
    children = []
    try:
        for _ in range(4):
            children.append(await asyncio.create_subprocess_exec(
                sys.executable, __file__, "worker", stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE))
        async with asyncio.timeout(25):
            for child in children:
                assert await child.stdout.readline() == b"ready\n"
            await guard.client.hset(guard.key, "until_ms", 0)
            for child in children:
                child.stdin.write(b"start\n")
            results = await asyncio.gather(*(p.stdout.readline() for p in children))
            assert results.count(b"probe\n") == 1 and results.count(b"blocked\n") == 3, results
            winner = children[results.index(b"probe\n")]
            await blocked(guard)
            assert guard.retry_after() <= 2
            if crash:
                winner.kill()
            else:
                winner.stdin.write(b"finish\n")
            for p in children:
                assert (await p.wait() != 0) == (crash and p == winner)
    finally:
        for p in children:
            if p.returncode is None:
                p.kill()
                await p.wait()


async def exercise(guard, pool):
    client = guard.client
    other = SharedBalanceGuard(client, pool + "-independent")
    peer = SharedBalanceGuard(client, pool)
    await pause(guard)
    await blocked(peer)
    async with other.admission():
        pass
    print("PASS 同池阻断，不同池可调用")

    await race(guard, crash=False)
    await guard.refresh()
    assert obs.balance_blocked._value.get() == 0
    print("PASS 4 个进程同时竞争，1 个探测，3 个跳过，跨进程指标恢复")

    await pause(guard)
    await race(guard, crash=True)
    await blocked(peer)
    await asyncio.sleep(2.1)
    async with peer.admission():
        assert await client.hget(guard.key, "mode") == b"probing"
    assert await client.hget(guard.key, "mode") == b"ready"
    print("PASS 探测进程被强制终止，租期结束后自动接管")

    # 故意让上轮成功结果在接管进程失败之后抵达，随后交换成功与失败。
    await pause(guard)
    await client.hset(guard.key, "until_ms", 0)
    async with guard.admission():
        await client.hset(guard.key, "until_ms", 0)
        await pause(peer)
    await blocked(peer)
    await client.hset(guard.key, "until_ms", 0)
    try:
        async with guard.admission():
            await client.hset(guard.key, "until_ms", 0)
            async with peer.admission():
                pass
            refuse()
    except APIStatusError:
        pass
    assert await client.hget(guard.key, "mode") == b"ready"
    try:
        async with guard.admission():
            await pause(peer)
            await client.hset(guard.key, "until_ms", 0)
            async with peer.admission():
                pass
            refuse()
    except APIStatusError:
        pass
    assert await client.hget(guard.key, "mode") == b"ready"
    assert obs.balance_coordination.labels("stale")._value.get() == 3
    print("PASS 过期探测成功、失败及旧请求余额错误均未覆盖新状态")

    stop = await asyncio.create_subprocess_exec("scripts/infra", "-p", pool, "stop", "redis")
    assert await stop.wait() == 0
    async with other.admission():
        pass
    await pause(other)
    await blocked(other)
    assert obs.balance_coordination.labels("fallback")._value.get() == 1
    print("PASS 断开临时 Redis，正常请求可继续，本地余额保护仍生效")


async def main():
    pool = os.environ["TEST_PROJECT"]
    if not re.fullmatch("salegent-balance-[a-f0-9]{12}", pool) or not __debug__:
        raise SystemExit("请通过 scripts/checks/check-model-balance 启动")
    client = TurnLease.configured().client
    try:
        guard = SharedBalanceGuard(client, pool, lease=2)
        if sys.argv[1:] == ["worker"]:
            await worker(guard)
        else:
            await exercise(guard, pool)
    finally:
        await client.aclose()


if __name__ == "__main__":
    asyncio.run(main())
