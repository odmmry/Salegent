"""请求链路和运行指标。标签只使用程序定义的枚举，日志不记录对话、凭证或工具参数。"""
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
from time import perf_counter
from uuid import uuid4

from fastapi import Response
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest, CONTENT_TYPE_LATEST

registry = CollectorRegistry()
trace = ContextVar("trace_id", default=None)
logger = logging.getLogger("uvicorn.error.salegent")
buckets = (.01, .05, .1, .25, .5, 1, 2, 5, 10, 15, 30, 45, 60, 90)


def duration(name, *labels):
    return Histogram(f"salegent_{name}_seconds", f"Elapsed seconds for {name}", labels,
                     registry=registry, buckets=buckets)


stream_latency = duration("stream_latency", "stage")
model_ttft = duration("model_ttft")
requests = duration("request", "endpoint", "outcome")
models = duration("llm", "stage", "outcome")
reads = duration("account_read", "part", "outcome")
tools = duration("tool", "tool", "outcome")
balance_blocked = Gauge("salegent_model_balance_blocked", "Confirmed upstream balance error awaiting successful probe", registry=registry)
balance_coordination = Counter("salegent_model_coordination", "Shared model protection events", ["outcome"], registry=registry)
last_coordination_failure = Gauge("salegent_last_model_coordination_failure_timestamp_seconds",
                                  "Unix time of last model Redis fallback", registry=registry)
balance_skips = Counter("salegent_model_balance_skips", "Upstream attempts avoided while paused", registry=registry)
leases = Counter("salegent_turn_leases", "Cross-process chat coordination", ["outcome"], registry=registry)
waits = duration("lock_wait", "outcome")
turns = Counter("salegent_turns", "Completed agent decisions by stop reason", ["reason"], registry=registry)
tokens = Counter("salegent_tokens", "Reported model token usage", ["direction"], registry=registry)
replays = Counter("salegent_receipt_hits", "Responses served from SQLite receipts", registry=registry)
repairs = Counter("salegent_repair_turns", "Turns with runtime corrections by final output check", ["outcome"], registry=registry)
resumptions = Counter("salegent_read_resumptions", "Read-only task resumptions by outcome", ["outcome"], registry=registry)
compactions = Counter("salegent_compactions", "History compactions", ["outcome"], registry=registry)
conflicts = Counter("salegent_revision_conflicts", "Rejected writes with mismatching revision", registry=registry)
last_conflict = Gauge("salegent_last_revision_conflict_timestamp_seconds",
                      "Unix time of last confirmed stale write", registry=registry)
# 初始化零值，首个请求发生前 Prometheus 也能取得基线。
for outcome in ("fallback", "stale"):
    balance_coordination.labels(outcome)
for status in ("success", "error", "rejected"):
    requests.labels("chat", status)
for stage in ("agent", "summary"):
    for status in ("success", "error"):
        models.labels(stage, status)
for label in ("success", "fallback"):
    compactions.labels(label)
for direction in ("input", "output"):
    tokens.labels(direction)


def headers():
    return {"X-Trace-Id": trace.get()} if trace.get() else {}


def event(name, level=logging.INFO, **fields):
    data = dict(time=datetime.now(timezone.utc).isoformat(), event=name, trace_id=trace.get(),
                level=logging.getLevelName(level), **fields)
    logger.log(level, json.dumps(data, ensure_ascii=False))


def observe(metric, start, outcome, *, details=None, **labels):
    elapsed = perf_counter() - start
    metric.labels(outcome=outcome, **labels).observe(elapsed)
    event(metric._name, outcome=outcome, elapsed_ms=round(elapsed*1000, 2), **labels, **(details or {}))


def revision_conflict(expected, actual, operation):
    conflicts.inc()
    last_conflict.set_to_current_time()
    event("session_revision_conflict", logging.ERROR, expected_revision=expected,
          actual_revision=actual, operation=operation)


def install(app, refresh=None):
    @app.get("/metrics", include_in_schema=False)
    async def metrics():
        if refresh is not None:
            await refresh()
        return Response(generate_latest(registry), headers={"Content-Type": CONTENT_TYPE_LATEST})

    @app.middleware("http")
    async def instrument(request, call_next):
        if not request.url.path.startswith("/api/user/agent/"):
            return await call_next(request)
        token = trace.set(uuid4().hex)
        start = perf_counter()
        request.state.started = start
        code = 500
        if request.url.path == "/api/user/agent/chat":
            event("chat_started")
        outcome = "error"
        try:
            response = await call_next(request)
            response.headers.update(headers())
            code = response.status_code
            outcome = "success" if code < 400 else "rejected" if code < 500 else "error"
            return response
        finally:
            endpoint = getattr(request.scope.get("route"), "name", "unknown")
            # 流式响应发出响应头尚未结束。耗时由后台任务记录，断线重连单独统计。
            if getattr(request.state, "stream_replay", False):
                endpoint = "run_events"
            if not getattr(request.state, "stream_owner", False):
                observe(requests, start, outcome, endpoint=endpoint, details={"status": code})
            trace.reset(token)
