"""员工工作台入口。每次请求由 Java 校验员工会话和岗位，模型没有发布工具。"""
import re
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response, HTTPException
import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.knowledge.document import Draft
from app.knowledge import intake
from app.knowledge.service_docs import Kind, ServiceDraft, TYPES, TOPICS, find, service_blocks
from app.knowledge.store import Library, Conflict
from app.infrastructure.service_urls import STORE_URL
from app.rag.guide_index import SOURCES
from app.rag.guide_policy import CONCEPTS


router = APIRouter(prefix="/api/admin/knowledge")


async def staff(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    cookie = request.cookies.get("SALEGENT_STAFF", "")
    token = request.headers.get("X-Staff-Session", "")
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,4096}", cookie) or not re.fullmatch("[a-f0-9]{64}", token):
        raise HTTPException(401, "请重新登录员工账号")
    try:
        async with httpx.AsyncClient(base_url=STORE_URL, timeout=3, trust_env=False) as client:
            res = await client.get("/api/admin/employees/knowledge-access",
                                   cookies={"SALEGENT_STAFF": cookie}, headers={"X-Staff-Session":token})
        if res.status_code in (401, 403):
            raise HTTPException(res.status_code, "员工登录已失效或当前岗位无权操作")
        res.raise_for_status()
        person = res.json()["data"]
        if person["role"] not in {"ADMIN","OPERATOR"} or not person["enabled"]:
            raise HTTPException(403, "当前岗位无权操作")
        return person
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        raise HTTPException(503, "员工身份验证服务暂不可用") from None


class Submission(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    draft: Draft | ServiceDraft
    revision: int = Field(ge=0)


class Decision(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    action: Literal["publish","reject","retry","restore","withdraw"]
    revision: int = Field(ge=0)


def perform(fn, *args):
    try:
        return fn(*args)
    except Conflict as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@router.get("")
def overview(person=Depends(staff)):
    return dict(**Library().overview(), sources=SOURCES, topics={k:v[0] for k,v in CONCEPTS.items()},
                service_types=TYPES, service_topics=TOPICS, intake_model=intake.enabled())


class Lookup(BaseModel):
    model_config = ConfigDict(extra="forbid",strict=True,str_strip_whitespace=True)
    query: str = Field(min_length=1,max_length=200)
    kind: Kind | None = None


@router.post("/lookup")
def lookup(body: Lookup, person=Depends(staff)):
    return find(body.query,kind=body.kind)


@router.post("/suggest")
async def suggest(body: intake.Intake, person=Depends(staff)):
    try:
        return await intake.suggest(body)
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from None


@router.post("/split")
def preview_split(body: ServiceDraft, person=Depends(staff)):
    perform(body.check)
    return [dict(heading=h,body=t) for h,t in service_blocks(body)]


@router.post("")
def submit(body: Submission, person=Depends(staff)):
    return dict(id=perform(Library().submit, body.draft, person["id"], body.revision))


@router.get("/{job}/preview")
def preview(job: int, person=Depends(staff)):
    return Library().preview(job)


@router.post("/{job}")
def decide(job: int, body: Decision, person=Depends(staff)):
    if person["role"] != "ADMIN" and body.action != "retry":
        raise HTTPException(403, "请由管理员核对后操作")
    perform(Library().decide, job, body.action, body.revision, person["id"])
    return dict(id=job)
