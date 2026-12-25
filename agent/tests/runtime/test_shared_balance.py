"""共享保护在 Redis 部分故障时的边界。跨进程原子性另由 scripts/checks/check-model-balance 验证。"""
import asyncio
from unittest.mock import AsyncMock, Mock

import httpx
from openai import APIStatusError
import pytest
from redis.exceptions import RedisError

from app.infrastructure import observability as obs
from app.model.redis_guard import SharedBalanceGuard, ModelPaused

pytestmark = pytest.mark.anyio


@pytest.fixture
def shared(monkeypatch):
    client = Mock()
    client.hget = AsyncMock(return_value=b"ready")
    client.register_script.side_effect = [AsyncMock(return_value=[b"ready", b"v1", 0]),
                                          AsyncMock(return_value=1)]
    now = [100.]
    guard = SharedBalanceGuard(client, "sample", clock=lambda: now[0])
    for field in ("balance_skips", "balance_blocked", "balance_coordination", "last_coordination_failure"):
        monkeypatch.setattr(obs, field, Mock())
    return guard, now


def unavailable(status=402, code="insufficient_balance_error"):
    response = httpx.Response(status, request=httpx.Request("POST", "https://test.invalid"))
    return APIStatusError("offline", response=response, body={"code": code})


@pytest.mark.parametrize("failure", ["enter", "finish"])
async def test_local_failure_outlasts_redis_reconnection(shared, failure):
    guard, now = shared
    getattr(guard, failure).side_effect = RedisError()
    error = unavailable()
    with pytest.raises(APIStatusError) as exc:
        async with guard.admission():
            raise error
    assert exc.value is error
    obs.last_coordination_failure.set_to_current_time.assert_called_once()
    getattr(guard, failure).side_effect = None
    now[0] += 5
    await guard.refresh()
    obs.balance_blocked.set.assert_called_with(1)
    with pytest.raises(ModelPaused):
        async with guard.admission():
            pytest.fail("重新连上 Redis 不能覆盖本地刚刚确认的故障")
    assert guard.retry_after() == 55
    now[0] += 55
    async with guard.admission():
        pass
    assert guard.retry_after() == 0
    assert guard.enter.await_count == 2


async def test_late_ready_read_does_not_override_unpublished_balance_error(shared):
    guard, _ = shared
    started, resume = asyncio.Event(), asyncio.Event()

    async def read(**kwargs):
        if not started.is_set():
            started.set()
            await resume.wait()
        return [b"ready", b"old", 0]

    async def late():
        with pytest.raises(ModelPaused):
            async with guard.admission():
                pytest.fail("延迟返回的 Redis 读取不应清除本地冷却")

    guard.enter.side_effect = read
    guard.finish.side_effect = RedisError()
    waiter = asyncio.create_task(late())
    await asyncio.wait_for(started.wait(), 1)
    try:
        with pytest.raises(APIStatusError):
            async with guard.admission():
                raise unavailable()
    finally:
        resume.set()
        await waiter
    assert guard.retry_after() == 60


async def test_redis_write_failure_never_replays_successful_request(shared):
    guard, _ = shared
    guard.enter.return_value = [b"probe", b"v1", 0]
    guard.finish.side_effect = RedisError()
    upstream = AsyncMock(return_value="ok")
    async with guard.admission():
        assert await upstream() == "ok"
    upstream.assert_awaited_once()
    with pytest.raises(ModelPaused):
        async with guard.admission():
            pytest.fail("探测结果未写回，需等待租期")
    guard.enter.assert_awaited_once()


async def test_short_retry_hint_does_not_shorten_lease_when_redis_disappears(shared):
    guard, now = shared
    guard.enter.return_value = [b"wait", b"probing", 30000]
    with pytest.raises(ModelPaused):
        async with guard.admission():
            pytest.fail()
    assert guard.retry_after() == 2
    now[0] += 5
    guard.enter.side_effect = OSError()
    with pytest.raises(ModelPaused):
        async with guard.admission():
            pytest.fail("其他进程仍然持有租期")


@pytest.mark.parametrize("error", [asyncio.CancelledError, TimeoutError, RuntimeError])
async def test_unsuccessful_probe_pauses_and_preserves_exception(shared, error):
    guard, _ = shared
    guard.enter.return_value = [b"probe", b"ticket", 0]
    with pytest.raises(error):
        async with guard.admission():
            raise error
    args = guard.finish.await_args.kwargs["args"]
    assert args[:2] == [b"ticket", "paused"] and args[-1] == 60000
    assert guard.retry_after() == 60


@pytest.mark.parametrize("status,code", [(402, "other"), (429, "insufficient_balance_error")])
async def test_unrelated_errors_are_not_published(shared, status, code):
    guard, _ = shared
    with pytest.raises(APIStatusError):
        async with guard.admission():
            raise unavailable(status, code)
    guard.finish.assert_not_called()


async def test_scraping_does_not_trigger_probe_or_hide_redis_error(shared):
    guard, _ = shared
    guard.client.hget.return_value = b"probing"
    await guard.refresh()
    obs.balance_blocked.set.assert_called_with(1)
    guard.client.hget.side_effect = RedisError()
    await guard.refresh()
    obs.balance_blocked.set.assert_called_once_with(1)
    guard.enter.assert_not_called()
    guard.finish.assert_not_called()
