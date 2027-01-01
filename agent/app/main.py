"""购物助手 HTTP 入口，挂载聊天、历史、方案和卡片事件接口，保留兼容性核对。"""
from typing import Literal
from contextlib import asynccontextmanager

from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict

from app.shopping.software import check
from app.api import chat, events, history, plans, streaming
from app.api.chat import leases, balance
from app.infrastructure.observability import install

@asynccontextmanager
async def lifespan(app):
    try:
        yield
    finally:
        await streaming.shutdown()
        await leases.aclose()


app = FastAPI(title="Salegent Decision", lifespan=lifespan)
for module in (chat, events, history, plans):
    app.include_router(module.router)
install(app, refresh=getattr(balance, "refresh", None))


class Check(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    platform: Literal["Windows", "macOS"]
    lt: bool


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/vba")
def check_vba(request: Check):
    requirements = {
        "product": "AutoCAD LT" if request.lt else "AutoCAD",
        "year": 2026, "feature": "VBA", "local": True,
    }
    fact = check(requirements, request.platform)
    return {"status": fact["status"], "source": fact.get("url"), "reviewedOn": fact.get("reviewed")}
