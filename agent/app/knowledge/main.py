"""独立知识服务。管理入口逐次核对员工权限，内部检索入口仅供本机服务调用。"""
import sqlite3

from fastapi import FastAPI, HTTPException

from app.knowledge.api import router
from app.knowledge.service_docs import find
from app.knowledge.contract import PublicQuery, PublicRule, SEARCH_PATH, SearchRequest, SearchResult
from app.knowledge.search import RevisionChanged, retrieve
from app.knowledge.research import router as public_records

app = FastAPI(title="Salegent Knowledge")
app.include_router(public_records)
app.include_router(router)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post(SEARCH_PATH, response_model=SearchResult)
def search(request: SearchRequest):
    """同步分词和推理在线程池运行，避免阻塞 FastAPI 事件循环。"""
    try:
        return retrieve(request)
    except RevisionChanged:
        raise HTTPException(409, "资料已更新，请重新核对") from None
    except sqlite3.Error:
        raise HTTPException(503, "资料库暂时不可读") from None


@app.post("/internal/v1/support/search", response_model=list[PublicRule])
def support(request: PublicQuery):
    try:
        return find(request.query,public=True)
    except sqlite3.Error:
        raise HTTPException(503, "商城资料暂不可读") from None
