"""核验购买卡片操作并更新本段对话。"""

import asyncio

import httpx
from fastapi import APIRouter, Cookie, HTTPException, Response
from pydantic import BaseModel, Field

from app.api import chat
from app.infrastructure import observability as obs
from app.infrastructure.service_urls import STORE_URL
from app.session.store import StaleSession
from app.tools.catalog import Shopping

router = APIRouter()


class CardAction(BaseModel):
    expected_revision: int | None = Field(None, ge=1, lt=2**62)
    continuation: str = Field(min_length=1, max_length=64)
    event: chat.CartEvent


@router.post("/api/user/agent/events")
async def card_action(
    body: CardAction,
    response: Response,
    token: str | None = Cookie(None, alias="SALEGENT_ACCESS"),
    guest: str | None = Cookie(None, alias="SALEGENT_CHAT"),
):
    """独立记录已发生的操作。网络重试只补记上下文，绝不再次加购。"""
    response.headers["Cache-Control"] = "no-store"
    async with chat.serial_turn(body.continuation):
        return await record_card(body, token, guest)


async def record_card(body, token, guest):
    binding, revision, context = await chat.resume(body.continuation, token, guest)
    if body.expected_revision is not None and body.expected_revision != revision:
        raise HTTPException(409, "会话已更新，请重新核对商品。")
    cookies = {"SALEGENT_ACCESS": token} if token else {}
    async with httpx.AsyncClient(
        base_url=STORE_URL, cookies=cookies, headers=obs.headers(), trust_env=False, timeout=5
    ) as client:
        note = await chat.remember_event(body.event, context, Shopping(client, bool(token), None, []))
    if note:
        context.adjustments = {}
        try:
            await asyncio.to_thread(
                chat.sessions.commit,
                body.continuation,
                binding,
                revision,
                context,
                dict(event=note, sku=body.event.sku),
            )
        except StaleSession:
            raise HTTPException(409, "会话已更新") from None
    return {"recorded": bool(note), "revision": revision + int(bool(note))}
