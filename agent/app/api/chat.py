"""购物助手与原有查单入口，负责身份、会话串行化及本轮请求提交。"""

import asyncio
import os
from contextlib import asynccontextmanager
from hashlib import sha256
from secrets import token_urlsafe
from time import perf_counter
from typing import Annotated, Literal
from uuid import UUID
from weakref import WeakValueDictionary

import httpx
from fastapi import APIRouter, Cookie, HTTPException, Query, Request, Response
from openai import AsyncOpenAI
from pydantic import BaseModel, ConfigDict, Field

from app.api import streaming
from app.infrastructure import observability as obs
from app.infrastructure.service_urls import STORE_URL
from app.memory import saved_plan
from app.memory.compression import TurnBudget
from app.model.availability import BalanceGuard, ModelPaused
from app.model.client import infer, reported_usage, tool_options
from app.model.redis_guard import SharedBalanceGuard
from app.model.stream import collect
from app.runtime.orchestration import run_agent_turn
from app.runtime.stream import current
from app.session.runs import RunJournal
from app.session.context import ChatContext, ContextStore, OrderContext
from app.session.lease import LeaseBusy, TurnLease
from app.session.store import ChatSessions, StalePlan, StaleSession
from app.shopping import filters, reselection
from app.shopping.schemas import Page, Purchase, Search
from app.tools.purchase import purchase
from app.runtime.tool_result import Stop
from app.tools.catalog import Shopping
from app.tools.memory import PlanMemory
from app.tools.orders import OrderTools

router = APIRouter()
contexts = ContextStore()
sessions = ChatSessions()
leases = TurnLease.configured()
balance = (
    SharedBalanceGuard(leases.client, os.getenv("SALEGENT_MODEL_POOL", "default"))
    if leases.client is not None
    else BalanceGuard()
)


# 弱引用让空闲锁随会话请求释放。锁只在当前进程有效，不跨进程持有 SQLite 事务。
_locks = WeakValueDictionary()


@asynccontextmanager
async def serial_turn(key):
    lock = _locks.setdefault(key, asyncio.Lock())
    start = perf_counter()
    try:
        await asyncio.wait_for(lock.acquire(), timeout=45)
    except TimeoutError:
        obs.observe(obs.waits, start, "timeout")
        raise HTTPException(503, "会话繁忙，请稍后重试", headers={"Retry-After": "2"}) from None
    try:
        async with leases.hold(key, start + 45):
            obs.observe(obs.waits, start, "acquired")
            yield
    except LeaseBusy:
        obs.observe(obs.waits, start, "timeout")
        raise HTTPException(503, "会话繁忙，请稍后重试", headers={"Retry-After": "2"}) from None
    finally:
        lock.release()


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    continuation: str | None = Field(default=None, max_length=64)
    question: str = Field(min_length=1, max_length=500)


def paused_response():
    return HTTPException(
        503,
        "购物助手暂时不可用，请稍后重试。",
        headers={"Retry-After": str(balance.retry_after() or 1), "X-Salegent-Assistant": "paused"},
    )


async def ask_model(question, orders, context=None, shopping=None):
    model = os.getenv("OPENAI_MODEL_ID")
    if not model or not os.getenv("OPENAI_API_KEY"):
        raise HTTPException(503, "尚未配置商城助手模型")
    async with AsyncOpenAI(max_retries=0, timeout=11) as client:
        budget = TurnBudget()

        async def generate(**request):
            create = client.chat.completions.create
            if (run := current.get()) and os.getenv("SALEGENT_MODEL_STREAM", "true").lower() == "true":
                return await collect(create, run, **request)
            return await create(**request)

        async def attempt(**request):
            try:
                async with balance.admission():
                    return await budget.invoke(generate, **request)
            except ModelPaused:
                raise paused_response() from None

        async def complete(messages, tools):
            start = perf_counter()
            outcome = "error"
            usage = {}
            attempts_before = budget.attempts
            try:
                after_citation = any(
                    call["function"]["name"] in {"cite_guide", "show_products"}
                    for msg in messages
                    for call in msg.get("tool_calls", [])
                )
                result = await infer(
                    attempt,
                    model=model,
                    messages=messages,
                    max_tokens=1024,
                    **tool_options(
                        model,
                        tools,
                        after_citation=after_citation,
                        confirmed_search=bool(shopping and shopping.confirmed_search),
                    ),
                )
                if result.usage:
                    usage = reported_usage(result.usage)
                    obs.tokens.labels("input").inc(result.usage.prompt_tokens)
                    obs.tokens.labels("output").inc(result.usage.completion_tokens)
                message = result.choices[0].message
                outcome = "success"
                return message
            finally:
                if budget.attempts > attempts_before:
                    obs.observe(
                        obs.models, start, outcome, details=usage, stage="agent" if tools else "summary"
                    )

        return await run_agent_turn(question, orders, complete, context=context, shopping=shopping)


@router.post("/api/user/agent/orders")
async def query(
    body: Question, response: Response, token: str | None = Cookie(None, alias="SALEGENT_ACCESS")
):
    response.headers["Cache-Control"] = "no-store"
    if not token:
        raise HTTPException(401, "请先登录")
    await verify_login(token)
    context = contexts.load(token, body.continuation) if body.continuation else OrderContext()
    if context is None:
        raise HTTPException(409, "查询上下文已失效，请重新提供下单日期或订单号。")
    result = await ask_model(body.question, OrderTools(token), context)
    if result["stop_reason"] == "model_error" and balance.retry_after():
        raise paused_response()
    if context.pending or context.order_id:
        result["continuation"] = contexts.save(token, context)
    return result


async def verify_login(token):
    try:
        async with httpx.AsyncClient(
            base_url=STORE_URL,
            headers=obs.headers(),
            trust_env=False,
            timeout=5,
            cookies={"SALEGENT_ACCESS": token},
        ) as client:
            me = await client.get("/api/user/account/me")
            if me.status_code == 401:
                raise HTTPException(401, "请重新登录")
            me.raise_for_status()
            customer = me.json().get("data")
            if not customer:
                raise HTTPException(401, "请重新登录")
            return customer
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, "暂时无法核实登录状态") from None


class CartEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sku: str = Field(min_length=1, max_length=100)
    status: Literal["added", "cancelled", "check"]


async def plan_owner(token):
    if not token:
        raise HTTPException(401, "请先登录")
    return owner_key(await verify_login(token))


async def chat_binding(token, guest=None, account=None):
    """登录用户以商城确认的账号标识续聊，浏览器和模型均不能指定记录归属。"""
    if token:
        owner = account or await plan_owner(token)
        return await asyncio.to_thread(sessions.bind_account, token, owner)
    if not guest:
        raise HTTPException(401, "请先登录")
    return f"guest:{guest}"


def owner_key(customer):
    if not isinstance(customer, dict) or type(customer.get("id")) is not int or not customer.get("username"):
        raise HTTPException(401, "无法确认账号")
    return sha256(f"plan:{customer['id']}:{customer['username']}".encode()).hexdigest()


def snapshot_id(conditions):
    import json

    return sha256(json.dumps(conditions, sort_keys=True).encode()).hexdigest()


class Chat(Question):
    expected_revision: int | None = Field(None, ge=1, lt=2**62)
    adjustment_id: str | None = Field(None, min_length=16, max_length=48)
    reprice: reselection.Reprice | None = None
    refresh_preview: str | None = Field(None, min_length=1, max_length=100)
    plan_version: str | None = Field(None, min_length=1, max_length=64)
    client_request_id: str | None = Field(None, min_length=1, max_length=80)
    event: CartEvent | None = None
    page: Page | None = None
    recent: list[Annotated[str, Field(max_length=100)]] = Field(default_factory=list, max_length=3)


async def remember_event(event, context, shopping):
    """只接受当前会话预览过的商品。点击结果不能作为交易凭证。"""
    if not event or not context.history or event.sku not in context.previews:
        return None
    context.previews.clear()
    context.preview_snapshot = {}
    note = "加购结果待核实"
    if event.status == "cancelled":
        note = "用户取消了这张加购卡片"
    elif event.status == "added" and shopping.signed_in:
        cart = await shopping.read("cart")
        if isinstance(cart, dict) and any(i.get("skuId") == event.sku for i in cart["items"]):
            note = "用户确认加购，已核对购物车中有此商品"
    if context.preview_name:
        note = f"{context.preview_name} · {note}"
    context.last_event = {"note": note}
    context.history[-1]["content"] += f"\n卡片事件：{note}。"
    return note


async def resume(key, token, guest, *, account=None):
    binding = await chat_binding(token, guest, account)
    if not key:
        return binding, 0, ChatContext()
    owners = [binding]
    if token and guest:
        owners.append("guest:" + guest)
    try:
        revision, context = await asyncio.to_thread(sessions.load, key, owners)
        return binding, revision, context
    except StaleSession:
        raise HTTPException(409, "对话已过期或身份已变化。") from None


@router.post("/api/user/agent/identity")
async def identity(response: Response, guest: str | None = Cookie(None, alias="SALEGENT_CHAT")):
    """首轮生成前建立游客身份，即使首条回复丢失，重试仍可找到同一条回执。"""
    response.headers["Cache-Control"] = "no-store"
    if not guest:
        response.set_cookie(
            "SALEGENT_CHAT", token_urlsafe(24), httponly=True, samesite="lax", path="/api/user/agent"
        )
    return {"ready": True}


def selection_response(response, data):
    """倒计时随时间递减，单独放到响应头，让有效期内重放的业务内容保持一致。"""
    if ttl := data.pop("adjustment_ttl_ms", None):
        response.headers["X-Salegent-Selection-TTL-Ms"] = str(ttl)
    return data


@router.post("/api/user/agent/chat")
async def chat(
    body: Chat,
    request: Request,
    response: Response,
    token: str | None = Cookie(None, alias="SALEGENT_ACCESS"),
    guest: str | None = Cookie(None, alias="SALEGENT_CHAT"),
):
    """续接码与身份同时匹配才读取历史。登录时只允许继承本浏览器的游客历史。"""
    response.headers["Cache-Control"] = "no-store"
    if not token and not guest:
        guest = token_urlsafe(24)
        response.set_cookie("SALEGENT_CHAT", guest, httponly=True, samesite="lax", path="/api/user/agent")
    account = await plan_owner(token) if token else None
    owner = "account:" + account if account else f"guest:{guest}"
    # 首轮还没有会话编号，按身份及请求号合并重试。后续请求按会话串行。
    request_id = body.client_request_id or token_urlsafe(24)
    receipt = sha256(repr((owner, body.continuation, request_id)).encode()).hexdigest()
    # 新动作未使用时，兼容升级前已有请求的指纹。
    serialized = body.model_dump_json(exclude={"refresh_preview"} if body.refresh_preview is None else None)
    fingerprint = sha256(serialized.encode()).hexdigest()

    async def execute():
        async with serial_turn(body.continuation or receipt):
            try:
                return await process_turn(body, token, guest, receipt, account, fingerprint)
            except StalePlan:
                obs.event("plan_memory", operation="validate", outcome="stale")
                raise HTTPException(412, "已保存的方案有变化或已失效，请重新核对。") from None

    if "text/event-stream" in request.headers.get("accept", ""):
        try:
            if str(UUID(request_id)) != request_id:
                raise ValueError
        except ValueError:
            raise HTTPException(422, "流式请求需要 UUID 格式的 client_request_id。") from None
        stream = await streaming.start(request, RunJournal(sessions, owner, request_id),
                                       receipt, fingerprint, execute)
        if cookie := response.headers.get("set-cookie"):
            stream.headers["set-cookie"] = cookie
        return stream
    return selection_response(response, await execute())


async def _journal(request: Request, run_id: UUID):
    token = request.cookies.get("SALEGENT_ACCESS")
    guest = request.cookies.get("SALEGENT_CHAT")
    if not token and not guest:
        raise HTTPException(401, "没有可恢复的身份。")
    binding = "account:" + await plan_owner(token) if token else "guest:" + guest
    return RunJournal(sessions, binding, str(run_id))


@router.get("/api/user/agent/runs/{run_id}/events")
async def run_events(run_id: UUID, request: Request, after: int = Query(0, ge=0)):
    return await streaming.subscribe(await _journal(request, run_id), after)


@router.post("/api/user/agent/runs/{run_id}/cancel")
async def cancel_run(run_id: UUID, request: Request):
    return await streaming.cancel(await _journal(request, run_id))


async def refresh_preview(shopping, context):
    """仅响应顾客对原确认卡的显式点击。复用购买校验，不调模型，不发起交易。"""
    shopping.context = context
    result = await purchase(shopping, Purchase(source="page"), previous_preview=context.preview_snapshot)
    if not isinstance(result, Stop) or result.reason != "preview":
        reasons = {
            "delisted": "原配置已经下架，请重新选择商品。",
            "out_of_stock": "原配置暂时缺货。需要我按之前的要求找替代款吗？",
            "requirement_mismatch": "最新配置或价格不符合原来的选购条件。需要我按原条件重新找吗？",
            "software_no_match": "当前配置无法确认满足软件要求，请重新核对。",
            "software_conflict": "当前配置与软件要求有冲突，请重新选择。",
            "interface_unverified": "暂时无法核对需要的接口，请重新确认。",
        }
        reason = getattr(result, "code", "")
        obs.event("preview_refresh", outcome="blocked" if reason in reasons else "unavailable")
        raise HTTPException(412, reasons.get(reason, "暂时无法核对原配置，请稍后再试。"))
    obs.event("preview_refresh", outcome="confirmed")
    data = dict(answer=result.answer, action="purchase", products=shopping.cards,
                tools=["prepare_purchase"], stop_reason="preview", model_calls=0)
    if shopping.evidence:
        data["evidence"] = shopping.evidence
    if shopping.checks:
        data["constraints"] = shopping.checks
    return data


async def process_turn(body, token, guest, receipt, account, fingerprint):
    run = current.get()

    async def get_owner():
        if not account:
            raise HTTPException(401, "请先登录")
        return account

    binding, revision, context = await resume(body.continuation, token, guest, account=account)
    obs.event(
        "session_loaded",
        revision=revision,
        history_turns=len(context.history) // 2,
        has_summary=bool(context.summary),
        recent_count=len(context.recent),
        seen_count=len(context.seen),
    )
    if body.client_request_id:
        try:
            cached = await asyncio.to_thread(sessions.replay, binding, receipt, fingerprint)
        except StaleSession:
            raise HTTPException(409, "请求内容或会话版本已变化，请刷新会话。") from None
        if cached:
            obs.replays.inc()
            obs.event("receipt_hit")
            if run:  # 复用旧的非流式回执时不会进入本轮 commit。
                await asyncio.to_thread(run.journal.finish, "done")
            return cached
    # 先检查同一请求的回执，再判断页面是否已落后，避免将旧页面的序号套到新商品上。
    if body.expected_revision is not None and body.expected_revision != revision:
        raise HTTPException(409, "会话已更新，请重新核对商品。")
    if body.plan_version and (body.continuation or body.reprice or body.page or body.event or body.recent):
        raise HTTPException(422, "请在新对话恢复选购方案")
    orders = OrderTools(token)
    prefix = None
    question = body.question
    page = body.page
    if body.refresh_preview:
        if (not body.continuation or body.expected_revision is None or body.plan_version or body.page
                or body.event or body.recent or body.adjustment_id or body.reprice):
            raise HTTPException(422, "请单独核对当前加购卡片。")
        if context.previews != [body.refresh_preview] or context.preview_snapshot.get("sku") != body.refresh_preview:
            raise HTTPException(412, "原加购卡片已失效，请重新选择商品。")
        question = "重新核对这款商品的配置和价格"
        page = Page(kind="product", sku=context.previews[0])
    change = None
    if body.adjustment_id:
        if (
            not body.continuation
            or body.reprice
            or body.plan_version
            or body.page
            or body.event
            or body.recent
        ):
            raise HTTPException(422, "请在当前选购会话中单独确认调整项。")
        change = filters.apply(context, body.adjustment_id)
        if not change:
            raise HTTPException(412, "这组选项已过期，请重新筛选。")
        question = "按选定方案调整：" + change[0] + "，其他条件不变，重新推荐一款。"
        prefix = "本次调整：" + change[0] + "。"
    offer_alternatives = context.adjustments.get("alternatives") if filters.current_options(context) else None
    context.adjustments = {}
    if body.reprice:
        if not token or not body.continuation or body.page or body.event:
            raise HTTPException(422, "请重新核查退货资格")
        prefix = await reselection.convert(context, body.reprice, orders)
        if not prefix:
            raise HTTPException(412, "原单试算已失效或当前无法核实，请重新查询退货资格。")
    context.offer = {}
    guard = None
    if body.plan_version:
        owner = await get_owner()
        plan = await asyncio.to_thread(saved_plan.update, sessions, owner)
        if not plan or plan["version"] != body.plan_version:
            raise HTTPException(412, "选购方案已更新或删除，请重新载入。")
        guard = (owner, plan["version"])
        saved_plan.restore(context, plan["conditions"])
        prefix = "已沿用保存的筛选条件，本次重新核对商品。"
        obs.event("plan_restored", fields=len(plan["conditions"]))
    cookies = {"SALEGENT_ACCESS": token} if token else {}
    async with httpx.AsyncClient(
        base_url=STORE_URL, cookies=cookies, headers=obs.headers(), trust_env=False, timeout=5
    ) as client:
        shopping = Shopping(
            client, bool(token), page, context.recent if body.continuation else body.recent
        )
        shopping.offer_alternatives = None if prefix else offer_alternatives
        if prefix:
            shopping.context = context
            shopping.confirmed_search = True
            shopping.locked_needs = (
                shopping.needs() if body.plan_version or change else {"budget_yuan": context.budget}
            )
            if change:
                shopping.adjusted_search = Search(display_limit=1, alternatives=change[1])
            shopping.prompt += (
                "本轮已由顾客确认选购条件，直接调用 catalog 沿用当前预算与筛选条件。禁止再查售后或更改预算。"
            )
        if body.continuation:
            shopping.attach_recall(sessions, body.continuation, binding)
        memory = PlanMemory(sessions, get_owner, shopping)
        memory.attach()
        note = await remember_event(body.event, context, shopping)
        if body.refresh_preview:
            result = await refresh_preview(shopping, context)
        else:
            result = await ask_model(question, orders, context, shopping)
    if prefix:
        result["answer"] = prefix + "\n" + result["answer"]
    if memory.card:
        result["plan_memory"] = memory.card
    if token and not saved_plan.incomplete(context) and (conditions := saved_plan.extract(context)):
        result["savable"] = dict(conditions=conditions, snapshot=snapshot_id(conditions))
    obs.turns.labels(result["stop_reason"]).inc()
    obs.event(
        "turn_finished", reason=result["stop_reason"], cards=len(result["products"]), action=result["action"]
    )
    if result["stop_reason"] == "model_error" and balance.retry_after():
        raise paused_response()
    if result["stop_reason"] in {"timeout", "model_error"}:
        raise HTTPException(503, result["answer"])
    result["revision"] = revision + 1
    result["preview_active"] = bool(context.previews)
    if result["action"] == "purchase":
        selected = result["products"][0]["sku"]
        # 展示优先级来自本会话的品类约束和偏好。字段值始终使用刚读取的 SKU。
        priorities = [spec["field"] for kind in ("filters", "preferences")
                      for spec in context.requirements.get(kind, []) if spec.get("field")]
        if priorities:
            result["preview_fields"] = list(dict.fromkeys(priorities))
        unknown = next(
            (
                card.get("unknown", [])
                for card in context.cards + context.inspected
                if card["sku"] == selected
            ),
            [],
        )
        must = context.requirements.get("must", "")
        gaps = [term for term in unknown if term not in must]
        if shopping.app_gap:
            gaps.append(shopping.app_gap)
        warnings = [shopping.change_note] if shopping.change_note else []
        if must or gaps:
            warnings.append("仍待核实：" + "、".join(([must] if must else []) + gaps))
        if warnings:
            result["warning"] = "\n".join(warnings)
    # 按钮还原产生的指令只执行一次。对话投影保留事件语义，原始展示文本仍在 transcript。
    history_question = "此前已载入一份选购方案，后续修改作用于当前任务。" if body.plan_version else question
    context.remember(history_question, result)
    turn = dict(
        question=question,
        answer=result["answer"],
        tools=result["tools"],
        cards=[{"name": c["name"], "sku": c["sku"]} for c in result["products"]],
        action=result["action"],
        evidence=result.get("evidence", []),
        event=note,
        compacted=result.get("compacted_messages", 0),
    )
    if result.get("adjustments"):
        turn["adjustment_labels"] = [row["label"] for row in result["adjustments"]]
    try:
        result["continuation"] = await asyncio.to_thread(
            sessions.commit,
            body.continuation,
            binding,
            revision,
            context,
            turn,
            receipt=(receipt, fingerprint, result) if body.client_request_id else None,
            plan_guard=memory.guard or guard,
            run_key=run.journal.key if run else None,
        )
    except StaleSession:
        raise HTTPException(409, "会话已更新，请重新载入。") from None
    obs.event("session_saved", revision=revision + 1)
    return filters.present_options(context, result)
