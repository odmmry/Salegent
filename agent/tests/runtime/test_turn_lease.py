from time import perf_counter
from unittest.mock import AsyncMock
import pytest
from redis.exceptions import ConnectionError
from app.session.lease import TurnLease, LeaseBusy

pytestmark = pytest.mark.anyio


async def test_release_after_failure_and_no_plain_identifiers():
    client = AsyncMock()
    client.set.return_value = True
    with pytest.raises(ValueError):
        async with TurnLease(client).hold('private-session', perf_counter()+1):
            raise ValueError
    key, owner = client.set.await_args.args
    assert 'private-session' not in key
    assert client.eval.await_args.args[2:] == (key, owner)
    assert client.set.await_args.kwargs['nx'] is True


async def test_busy_is_not_a_redis_outage():
    client = AsyncMock()
    client.set.return_value = False
    with pytest.raises(LeaseBusy):
        async with TurnLease(client).hold('chat', perf_counter()+0.03):
            pytest.fail("另一个进程持有锁")
    client.eval.assert_not_called()


async def test_outage_reuses_local_guard_with_cooldown():
    client = AsyncMock()
    client.set.side_effect = ConnectionError()
    lease = TurnLease(client)
    for _ in range(2):
        async with lease.hold('chat', perf_counter()+1):
            assert lease.retry_at > perf_counter()
    client.set.assert_awaited_once()
    client.eval.assert_not_called()
    await lease.aclose()
    assert not lease._cleanups


@pytest.mark.parametrize("failed_at", ["set", "release"])
async def test_uncertain_lease_cleanup_only_uses_original_token(monkeypatch, failed_at):
    """无论丢失加锁还是解锁响应，本轮结束后都用原令牌安全清理。"""
    import asyncio
    from app.session.lease import RELEASE

    client = AsyncMock()
    lease = TurnLease(client)
    if failed_at == "set":
        client.set.side_effect = ConnectionError()
        client.eval.side_effect = [ConnectionError(), 0]
    else:
        client.set.return_value = True
        client.eval.side_effect = [ConnectionError(), ConnectionError(), 1]
    delay = AsyncMock()
    monkeypatch.setattr("app.session.lease.asyncio.sleep", delay)
    async with lease.hold("chat", perf_counter()+1):
        assert not lease._cleanups
    assert len(lease._cleanups) == 1
    await asyncio.gather(*lease._cleanups)
    key, owner = client.set.await_args.args
    assert [c.args for c in delay.await_args_list] == [(3,), (6,)]
    assert all(c.args == (RELEASE, 1, key, owner) for c in client.eval.await_args_list)
    assert not lease._cleanups
    await lease.aclose()


async def test_unreachable_redis_stops_attempts_and_leaves_ttl(monkeypatch):
    client = AsyncMock()
    client.eval.side_effect = ConnectionError()
    lease = TurnLease(client)
    monkeypatch.setattr("app.session.lease.asyncio.sleep", AsyncMock())
    await lease._reconcile("key", "original")
    assert client.eval.await_count == 4


async def test_redis_timeout_during_contention_does_not_bypass_known_holder():
    client = AsyncMock()
    client.set.side_effect = [False, ConnectionError(), True]
    lease = TurnLease(client)
    async with lease.hold("chat", perf_counter()+2):
        assert client.set.await_count == 3
        assert lease.retry_at == 0
    assert not lease._cleanups
    await lease.aclose()


async def test_contended_turn_stays_busy_if_redis_stops_responding():
    client = AsyncMock()
    client.set.side_effect = [False] + [ConnectionError()] * 8
    lease = TurnLease(client)
    with pytest.raises(LeaseBusy):
        async with lease.hold("chat", perf_counter()+0.35):
            pytest.fail("已知存在其他持有者时不能降级为并发推理")
    assert client.set.await_count >= 2
    assert lease.retry_at == 0
    await lease.aclose()
