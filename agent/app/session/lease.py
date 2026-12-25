"""同一台服务器上多个 Agent 进程共用短租约。历史、回执和最终版本检查仍归 SQLite。"""
import asyncio
from contextlib import asynccontextmanager
from hashlib import sha256
import os
from secrets import token_urlsafe
from time import perf_counter

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

from app.infrastructure import observability as obs


# 租约长于常规推理预算。超时的老进程不能清掉接手者的租约。
RELEASE = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""


class TurnLease:
    def __init__(self, client=None):
        self.client = client
        self.retry_at = 0.0
        self._cleanups = set()

    async def aclose(self):
        for task in list(self._cleanups):
            task.cancel()
        await asyncio.gather(*self._cleanups, return_exceptions=True)
        if self.client is not None:
            await self.client.aclose()

    async def _reconcile(self, name, owner):
        """Redis 超时不代表命令未执行。冷却后仅释放原请求持有的租约，最终由 TTL 兜底。"""
        for delay in (3, 6, 12, 24):
            await asyncio.sleep(delay)
            try:
                if await self.client.eval(RELEASE, 1, name, owner):
                    obs.leases.labels("reclaimed").inc()
                    obs.event("turn_lease", outcome="reclaimed")
                return
            except (RedisError, OSError):
                continue

    def _schedule_cleanup(self, name, owner):
        if len(self._cleanups) >= 64:
            obs.leases.labels("cleanup_skipped").inc()
            return
        task = asyncio.create_task(self._reconcile(name, owner))
        self._cleanups.add(task)
        task.add_done_callback(self._cleanups.discard)

    @classmethod
    def configured(cls):
        if os.getenv("SALEGENT_REDIS_ENABLED", "").lower() != "true":
            return cls()
        password = os.environ["SALEGENT_REDIS_PASSWORD"]
        return cls(Redis(host=os.getenv("SALEGENT_REDIS_HOST", "127.0.0.1"), port=int(os.getenv("SALEGENT_REDIS_PORT","16379")), password=password, socket_connect_timeout=0.2,
                         socket_timeout=0.2, retry=Retry(NoBackoff(), 0)))

    def fallback(self):
        self.retry_at = perf_counter() + 3
        obs.leases.labels("fallback").inc()
        obs.event("turn_lease", outcome="fallback")

    @asynccontextmanager
    async def hold(self, key, deadline):
        if self.client is None or not key:
            yield
            return
        if perf_counter() < self.retry_at:
            obs.leases.labels("bypass").inc()
            obs.event("turn_lease", outcome="bypass")
            yield
            return
        name = "salegent:turn:v1:" + sha256(key.encode()).hexdigest()
        owner = token_urlsafe(24)
        acquired = False
        uncertain = False
        observed_busy = False
        retry_delay = 0.08
        try:
            while perf_counter() < deadline:
                try:
                    acquired = await self.client.set(name, owner, nx=True, px=65000)
                except asyncio.CancelledError:
                    uncertain = True
                    raise
                except (RedisError, OSError):
                    uncertain = True
                    if not observed_busy:
                        self.fallback()
                        break
                    # 已观察到其他持有者。等待期间的通信超时不能视为对方已释放租约。
                    obs.leases.labels("wait_error").inc()
                if acquired:
                    obs.leases.labels("acquired").inc()
                    obs.event("turn_lease", outcome="acquired")
                    break
                observed_busy = True
                await asyncio.sleep(min(retry_delay, max(0.0, deadline - perf_counter())))
                retry_delay = min(retry_delay * 2, 0.5)
            else:
                obs.leases.labels("timeout").inc()
                obs.event("turn_lease", outcome="timeout")
                raise LeaseBusy
            yield
        finally:
            if acquired:
                try:
                    uncertain = True
                    released = await self.client.eval(RELEASE, 1, name, owner)
                    uncertain = False
                    if not released:
                        obs.leases.labels("lost").inc()
                        obs.event("turn_lease", outcome="lost")
                except (RedisError, OSError):
                    self.fallback()
                finally:
                    if uncertain:
                        self._schedule_cleanup(name, owner)
            elif uncertain:
                self._schedule_cleanup(name, owner)


class LeaseBusy(Exception):
    pass
