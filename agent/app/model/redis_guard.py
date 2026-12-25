"""同一额度池的进程共享冷却与探测资格。Redis 不可达时保留单进程保护。"""
from contextlib import asynccontextmanager
from hashlib import sha256
from secrets import token_hex
from time import monotonic

from openai import APIStatusError
from redis.exceptions import RedisError

from app.infrastructure import observability as obs
from app.model.availability import BalanceGuard, ModelPaused, balance_error


# 每个额度池只有一个状态记录。使用 Redis 时钟，避免跨进程时钟偏差。
# 健康状态只读，普通请求携带同一代编号。只有第一次故障能使该代失效。
ENTER = """
local t = redis.call('TIME')
local now = t[1]*1000 + math.floor(t[2]/1000)
local state = redis.call('HMGET', KEYS[1], 'mode', 'version', 'until_ms')
if not state[1] then
    redis.call('HSET', KEYS[1], 'mode','ready','version',ARGV[1],'until_ms',0)
    return {'ready',ARGV[1],0}
end
if state[1]=='ready' then return {'ready',state[2],0} end
local remaining = tonumber(state[3]) - now
if remaining>0 then return {'wait',state[1],remaining} end
redis.call('HSET', KEYS[1], 'mode','probing','version',ARGV[1],'until_ms',now+ARGV[2])
return {'probe',ARGV[1],0}
"""

# 只接受当前代的结果。即便没有新进程接管，过期探测也不能把状态改回正常。
FINISH = """
local t = redis.call('TIME')
local now = t[1]*1000 + math.floor(t[2]/1000)
local state = redis.call('HMGET', KEYS[1], 'mode', 'version', 'until_ms')
if state[2]~=ARGV[1] then return 0 end
if state[1]=='probing' and tonumber(state[3])<=now then return 0 end
if ARGV[2]=='ready' and state[1]~='probing' then return 0 end
redis.call('HSET', KEYS[1], 'mode',ARGV[2],'version',ARGV[3],'until_ms',now+ARGV[4])
return 1
"""


class SharedBalanceGuard(BalanceGuard):
    """探测租期覆盖一次模型请求的超时。每个进程仍保有最近一次观察，供断网时降级。"""

    def __init__(self, client, pool, *, cooldown=60, lease=45, clock=monotonic):
        super().__init__(cooldown, clock)
        self.client = client
        self.key = 'salegent:model:v1:' + sha256(pool.encode()).hexdigest()
        self.lease_ms = int(lease * 1000)
        self.enter = client.register_script(ENTER)
        self.finish = client.register_script(FINISH)
        self.reconnect_at = 0
        self.local_until = 0
        self.waiting_for_probe = False

    def retry_after(self):
        delay = super().retry_after()
        return min(2, delay) if self.waiting_for_probe else delay

    def _pause(self):
        self.waiting_for_probe = False
        super()._pause()

    def _local_only(self):
        # 断网期间确认的故障没有共享版本，不能用旧的 ready 提前放行，
        # 也不能盲目覆盖其他进程之后成功得到的新版本。
        return self.probing or self.clock() < max(self.reconnect_at, self.local_until)

    def _report(self, outcome):
        obs.balance_coordination.labels(outcome).inc()
        obs.event("model_coordination", outcome=outcome)

    def _offline(self):
        self.reconnect_at = self.clock() + 3
        obs.last_coordination_failure.set_to_current_time()
        self._report("fallback")

    async def refresh(self):
        """即使恢复发生在别的进程，指标也要跟上。采集绝不触发探测。"""
        if self._local_only():
            return
        try:
            mode = await self.client.hget(self.key, "mode")
        except (RedisError, OSError):
            return
        if not self._local_only():
            obs.balance_blocked.set(int(mode not in (None, b"ready")))

    async def _commit(self, ticket, recovered):
        target = "ready" if recovered else "paused"
        delay = 0 if recovered else int(self.cooldown * 1000)
        try:
            accepted = await self.finish(keys=[self.key], args=[ticket, target, token_hex(16), delay])
        except (RedisError, OSError):
            self._offline()
            # 不让 Redis 写入失败覆盖原始模型结果。已发出的探测由租期兜底。
            if not recovered:
                self._pause()
                self.local_until = self.until
            return
        if not accepted:
            self._report("stale")
        elif recovered:
            self.until = None
            obs.balance_blocked.set(0)
            obs.event("model_availability", outcome="recovered")
        else:
            self._pause()

    @asynccontextmanager
    async def admission(self):
        decision = None
        if not self._local_only():
            try:
                decision = await self.enter(keys=[self.key], args=[token_hex(16), self.lease_ms])
            except (RedisError, OSError):
                self._offline()
        # 只在准入查询失败时使用本地保护。绝不因执行或回写失败再次调用模型。
        # 等待 Redis 响应时，另一条请求可能刚确认了无法共享的余额故障。
        # 不能让迟到的准入结果清空本地冷却时间。
        if decision is None or self.clock() < self.local_until:
            generation = self.generation
            try:
                with self.permit():
                    yield
            finally:
                if self.generation != generation and self.until is not None:
                    self.local_until = self.until
            return

        action, ticket, remaining = decision
        self.waiting_for_probe = action == b"wait" and ticket == b"probing"
        if action == b"wait":
            self.until = self.clock() + remaining / 1000
            seconds = self.retry_after()
            obs.balance_blocked.set(1)
            obs.balance_skips.inc()
            obs.event("model_availability", outcome="skipped", retry_after=seconds)
            raise ModelPaused

        probe = action == b"probe"
        if probe:
            self.waiting_for_probe = True
            self.until = self.clock() + self.lease_ms/1000
            obs.balance_blocked.set(1)
            obs.event("model_availability", outcome="probe")
        else:
            self.until = None
            obs.balance_blocked.set(0)
        recovered = False
        try:
            yield
            recovered = True
        except APIStatusError as exc:
            if balance_error(exc) and not probe:
                await self._commit(ticket, False)
            raise
        finally:
            if probe:
                await self._commit(ticket, recovered)
