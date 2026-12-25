"""检索服务 v1 契约。只传检索范围和问题，不传会话、登录凭证、原始上传文件或向量。"""
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.rag.guide_index import SOURCES
from app.rag.guide_policy import CONCEPTS
from app.rag.guide_scope import ENGINE_NAMES

Platform = Literal["all", "windows", "mac", "linux"]
SEARCH_PATH = "/internal/v1/guides/search"


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SearchRequest(Message):
    product: str = Field(min_length=1, max_length=60)
    release: str = Field(min_length=1, max_length=30)
    platform: Platform | None
    query: str = Field(min_length=1, max_length=200)
    required: list[str] = Field(max_length=len(CONCEPTS))
    limit: int = Field(default=3, ge=1, le=6)
    revision: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def scope(self):
        if self.product not in {name.casefold() for name in SOURCES} or not set(self.required) <= CONCEPTS.keys():
            raise ValueError("产品或主题未注册")
        if self.product in ENGINE_NAMES and self.platform is None:
            raise ValueError("引擎需要明确开发平台或通用范围")
        return self


class Passage(Message):
    id: str = Field(pattern="^[a-z0-9_]+$", max_length=96)
    product: str
    release: str
    platform: Platform
    heading: str
    topics: list[str] = Field(min_length=1, max_length=len(CONCEPTS))
    text: str = Field(min_length=1, max_length=20000)
    title: str
    url: str
    reviewed: str
    page: int | None = Field(default=None, ge=1, le=1000)


class SearchResult(Message):
    revision: str = Field(pattern="^[a-f0-9]{64}$")
    passages: list[Passage] = Field(max_length=6)
    mode: Literal["hybrid", "bm25", "no_match"]
    pool: int = Field(ge=0)
    supplements: int = Field(ge=0)
    before_coverage: int = Field(ge=0)
    coverage: int = Field(ge=0)
    reordered: bool

    def check(self, request: SearchRequest):
        """即使服务返回 200，也要核对每段引文的适用范围和厂商域名。"""
        if request.revision and request.revision != self.revision:
            raise ValueError("资料版本变化")
        if len(self.passages) > request.limit or len({p.id for p in self.passages}) != len(self.passages):
            raise ValueError("候选数量异常")
        for row in self.passages:
            source = urlsplit(row.url)
            if (row.product.casefold() != request.product or row.release.casefold() != request.release
                    or row.platform not in ("all", request.platform)
                    or not set(row.topics) <= CONCEPTS.keys()
                    or source.scheme != "https" or source.netloc != SOURCES.get(row.product)):
                raise ValueError("证据越界")
        return self


class PublicQuery(Message):
    query: str = Field(min_length=1, max_length=200)


class PublicRule(Message):
    """对话服务只接受公开类型。内部案例与参考资料没有此协议的序列化路径。"""
    id: str = Field(pattern=r"^svc_\d+_\d+$")
    kind: Literal["faq","policy"]
    title: str = Field(max_length=80)
    heading: str = Field(max_length=80)
    text: str = Field(min_length=1,max_length=1200)
    topic: str
    reviewed: str
