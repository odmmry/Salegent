"""读取、列出及删除当前顾客的会话。"""

import asyncio

from fastapi import APIRouter, Cookie, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from app.api import chat
from app.session.store import StaleSession

router = APIRouter()


class Resume(BaseModel):
    continuation: str = Field(min_length=1, max_length=64)
    before: int | None = Field(None, ge=1, lt=2**62)


@router.post("/api/user/agent/history")
async def history(
    body: Resume,
    response: Response,
    token: str | None = Cookie(None, alias="SALEGENT_ACCESS"),
    guest: str | None = Cookie(None, alias="SALEGENT_CHAT"),
):
    """刷新后以续接码和同一身份恢复对话，不把聊天内容放入浏览器持久存储。"""
    response.headers["Cache-Control"] = "no-store"
    if not token and not guest:
        raise HTTPException(409, "没有可恢复的对话")
    binding = await chat.chat_binding(token, guest)
    try:
        page = await asyncio.to_thread(
            chat.sessions.transcript, body.continuation, binding, body.before, include_adjustments=True
        )
        chat.selection_response(response, page["turns"][-1])
        return page
    except StaleSession:
        raise HTTPException(409, "没有可恢复的对话") from None


class ChatCursor(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expires: float = Field(gt=0, allow_inf_nan=False)
    continuation: str = Field(min_length=1, max_length=64)


class ChatList(BaseModel):
    model_config = ConfigDict(extra="forbid")
    before: ChatCursor | None = None


class DeleteChat(BaseModel):
    model_config = ConfigDict(extra="forbid")
    continuation: str = Field(min_length=1, max_length=64)
    revision: int = Field(ge=1, lt=2**62)


@router.post("/api/user/agent/conversations")
async def conversations(
    body: ChatList, response: Response, token: str | None = Cookie(None, alias="SALEGENT_ACCESS")
):
    """仅供本人在界面选择历史对话，不注册为模型工具。"""
    response.headers["Cache-Control"] = "no-store"
    binding = await chat.chat_binding(token)
    cursor = (body.before.expires, body.before.continuation) if body.before else None
    return await asyncio.to_thread(chat.sessions.conversations, binding, cursor)


@router.post("/api/user/agent/conversations/delete")
async def delete_conversation(
    body: DeleteChat, response: Response, token: str | None = Cookie(None, alias="SALEGENT_ACCESS")
):
    response.headers["Cache-Control"] = "no-store"
    binding = await chat.chat_binding(token)
    async with chat.serial_turn(body.continuation):
        try:
            await asyncio.to_thread(chat.sessions.delete, binding, body.continuation, body.revision)
        except StaleSession:
            raise HTTPException(409, "对话已更新或不可用，请刷新列表。") from None
    return {"deleted": True}
