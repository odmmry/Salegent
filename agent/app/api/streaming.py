"""SSE 订阅与执行解耦。重连只读日志和回执，停止才撤销执行权。"""
import asyncio
import json
from time import perf_counter

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from app.infrastructure import observability as obs
from app.runtime.stream import LiveTurn, current
from app.session.store import StalePlan, StaleSession

_tasks: dict[str, asyncio.Task] = {}
_waiters: dict[str, set[asyncio.Event]] = {}


def _notify(key):
    for waiter in _waiters.get(key, ()):
        waiter.set()


async def shutdown():
    tasks = list(_tasks.values())
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def _watch(journal, worker):
    # 停止请求可到达另一实例。提交权限由 SQLite 同事务校验，此处只负责尽快释放资源。
    while not worker.done():
        await asyncio.sleep(.4)
        if await asyncio.to_thread(journal.interrupted):
            if not worker.done() and not worker.cancelling():
                worker.cancel()
            return


async def _produce(run, execute):
    journal = run.journal
    context = current.set(run)
    code, outcome = 500, "error"
    watcher = asyncio.create_task(_watch(journal, asyncio.current_task()))
    try:
        async with asyncio.timeout(journal.max_seconds):
            result = await execute()
            run.timing("feedback")
            if result.get("answer"):
                run.timing("text")
            code, outcome = 200, "success"
    except asyncio.CancelledError:
        status = await asyncio.to_thread(journal.finish, "cancelled")
        code, outcome = (200, "success") if status == "done" else (499, "rejected")
    except HTTPException as exc:
        code = exc.status_code
        outcome = "rejected" if code < 500 else "error"
        headers = {k: v for k, v in (exc.headers or {}).items()
                   if k.lower() in ("x-salegent-assistant", "retry-after")}
        await asyncio.to_thread(journal.finish, "failed", dict(status=code, detail=exc.detail, headers=headers))
    except Exception as exc:
        obs.event("stream_failure", reason=type(exc).__name__)
        await asyncio.to_thread(journal.finish, "failed", dict(status=503, detail="本次查询中断，请稍后重试。"))
    finally:
        run.notify()
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)
        current.reset(context)
        obs.observe(obs.requests, run.started, outcome, endpoint="chat", details={"status": code})


async def start(request, journal, receipt, fingerprint, execute):
    try:
        created = await asyncio.to_thread(journal.reserve, receipt, fingerprint, obs.trace.get())
    except StaleSession:
        raise HTTPException(409, "请求编号已用于其他内容。") from None
    if created:
        request.state.stream_owner = True
        run = LiveTurn(journal, request.state.started, lambda: _notify(journal.key))
        task = asyncio.create_task(_produce(run, execute))
        _tasks[journal.key] = task
        task.add_done_callback(lambda _: _tasks.pop(journal.key, None))
    else:
        request.state.stream_replay = True
    return await subscribe(journal, 0)


async def cancel(journal):
    status = await asyncio.to_thread(journal.finish, "cancelled")
    if not status:
        raise HTTPException(404, "没有可停止的请求。")
    _notify(journal.key)
    task = _tasks.get(journal.key)
    if task and status == "cancelled" and not task.cancelling():
        task.cancel()
    return {"status": status}


def _encode(seq, event):
    return f"id: {seq}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"


async def _terminal(journal, row):
    if row["status"] == "cancelled":
        return dict(type="cancelled")
    if row["status"] == "failed":
        return dict(type="error", **row["error"])
    try:
        result = await asyncio.to_thread(journal.sessions.replay, journal.binding,
                                         row["receipt"], row["fingerprint"])
    except StaleSession:
        result = None
    except StalePlan:
        return dict(type="error", status=412, detail="方案已更新，请重新核对。")
    if not result:
        return dict(type="error", status=409, detail="对话已变化，请刷新后查看。")
    return dict(type="final", result=result, trace=row["trace"])


async def subscribe(journal, after):
    try:
        first = await asyncio.to_thread(journal.read, after)
    except StaleSession:
        raise HTTPException(409, "无效的事件位置。") from None
    if not first:
        raise HTTPException(404, "运行记录不存在或已过期。")

    async def events():
        # 同进程由发布者即时唤醒。不同进程和丢失通知时有限频率回查。
        waiter = asyncio.Event()
        listeners = _waiters.setdefault(journal.key, set())
        listeners.add(waiter)
        # 注册监听之前可能已有新事件，首次等待前主动补读一次。
        waiter.set()
        try:
            async for frame in frames(waiter):
                yield frame
        finally:
            listeners.discard(waiter)
            if not listeners:
                _waiters.pop(journal.key, None)

    async def frames(waiter):
        cursor, row = after, first
        yield ": connected\n\n"
        heartbeat = perf_counter()
        while row:
            for event in row["events"]:
                cursor += 1
                yield _encode(cursor, event)
            if row["status"] != "running":
                yield _encode(row["seq"] + 1, await _terminal(journal, row))
                return
            if perf_counter() - heartbeat >= 8:
                yield ": keep-alive\n\n"
                heartbeat = perf_counter()
            try:
                timeout = 8 if journal.key in _tasks else .35
                await asyncio.wait_for(waiter.wait(), timeout=timeout)
            except TimeoutError:
                pass
            waiter.clear()
            row = await asyncio.to_thread(journal.read, cursor)

    return StreamingResponse(events(), media_type="text/event-stream", headers={
        "Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no",
        "X-Run-Trace": first["trace"],
    })
