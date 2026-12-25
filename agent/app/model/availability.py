"""单进程模型调用保护。明确的账户余额故障跨会话生效，恢复探测只借用顾客本次请求。"""
from contextlib import asynccontextmanager, contextmanager
from math import ceil
from time import monotonic

from openai import APIStatusError

from app.infrastructure import observability as obs


def balance_error(exc):
    """只记录供应商状态与固定分类，不写入原始错误信息或凭证。"""
    insufficient = exc.status_code == 402 and exc.code == "insufficient_balance_error"
    obs.event("model_http_error", status=exc.status_code, reason="balance" if insufficient else "http")
    return insufficient


class ModelPaused(Exception):
    """此次请求没有获得上游调用名额。"""


class BalanceGuard:
    """一次只放行一个恢复探测。旧请求即使晚返回也不能改变新一轮状态。"""

    def __init__(self, cooldown=60, clock=monotonic):
        self.cooldown = cooldown
        self.clock = clock
        self.until = None
        self.probing = False
        self.generation = 0

    def retry_after(self):
        if self.until is None:
            return 0
        return 2 if self.probing else max(1, ceil(self.until - self.clock()))

    def _pause(self):
        self.generation += 1
        self.probing = False
        self.until = self.clock() + self.cooldown
        obs.balance_blocked.set(1)
        obs.event("model_availability", outcome="paused", retry_after=self.cooldown)

    @asynccontextmanager
    async def admission(self):
        with self.permit():
            yield

    @contextmanager
    def permit(self):
        # 进入和退出都没有 await，在同一个事件循环内完成状态切换。网络调用期间不持锁。
        generation = self.generation
        probe = self.until is not None
        if probe:
            if self.probing or self.clock() < self.until:
                obs.balance_skips.inc()
                obs.event("model_availability", outcome="skipped", retry_after=self.retry_after())
                raise ModelPaused
            self.probing = True
            obs.event("model_availability", outcome="probe")
        try:
            yield
        except APIStatusError as exc:
            if balance_error(exc) and not probe and generation == self.generation:
                self._pause()
            raise
        else:
            if probe:
                self.generation += 1
                self.until = None
                self.probing = False
                obs.balance_blocked.set(0)
                obs.event("model_availability", outcome="recovered")
        finally:
            # 探测期间超时、连接中断、余额仍不足或任务被取消，都要释放探测资格。
            if probe and self.probing:
                self._pause()
