"""查询、保存和删除经顾客确认的选购方案。"""

import asyncio
from typing import Literal

from fastapi import APIRouter, Cookie, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from app.api import chat
from app.memory import saved_plan
from app.session.store import StaleSession

router = APIRouter()


class PlanChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: Literal["get", "save", "delete"] = "get"
    continuation: str | None = Field(None, min_length=1, max_length=64)
    version: str | None = Field(None, min_length=1, max_length=64)
    snapshot: str | None = Field(None, max_length=64)


@router.post("/api/user/agent/plan")
async def plan(
    body: PlanChange, response: Response, token: str | None = Cookie(None, alias="SALEGENT_ACCESS")
):
    response.headers["Cache-Control"] = "no-store"
    owner = await chat.plan_owner(token)
    conditions = None
    try:
        if body.operation == "save":
            if not body.continuation:
                raise HTTPException(422, "缺少选购会话")
            binding = await chat.chat_binding(token, account=owner)
            _, context = await asyncio.to_thread(chat.sessions.load, body.continuation, [binding])
            if saved_plan.incomplete(context):
                raise HTTPException(409, saved_plan.INCOMPLETE)
            conditions = saved_plan.extract(context)
            if not conditions or body.snapshot != chat.snapshot_id(conditions):
                raise StaleSession
        return await asyncio.to_thread(
            saved_plan.update,
            chat.sessions,
            owner,
            operation=body.operation,
            version=body.version,
            conditions=conditions,
        )
    except StaleSession:
        raise HTTPException(409, "选购条件已变化，请刷新后重新确认") from None
