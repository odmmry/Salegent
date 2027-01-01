"""只有商城能独立判断资格时才提前截取 Top-K。其余请求继续逐页核验。"""
import os
import unicodedata

import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.infrastructure import observability as obs
from app.runtime.tool_result import Feedback
from app.shopping.values import NUMERIC


class _Variant(BaseModel):
    model_config = ConfigDict(strict=True)
    skuId: str = Field(min_length=1)
    available: int = Field(gt=0)
    totalFen: int = Field(ge=0)
    attributes: dict[str, str]


class _Model(BaseModel):
    model_config = ConfigDict(strict=True)
    id: str = Field(min_length=1)
    category: str
    name: str
    brand: str | None = None
    contentVersion: int = Field(gt=0)


class _Group(BaseModel):
    model: _Model
    variants: list[_Variant] = Field(min_length=1, max_length=3)


class _Category(BaseModel):
    id: str = Field(min_length=1)
    label: str


class StoreRanking(BaseModel):
    model_config = ConfigDict(strict=True)
    categories: list[_Category]
    matched: int = Field(ge=0)
    comparable: int = Field(ge=0)
    rankedSkus: list[str] = Field(max_length=3)
    groups: list[_Group] = Field(max_length=3)

    def consistent(self, category, search):
        skus = [v.skuId for g in self.groups for v in g.variants]
        if (category not in {c.id for c in self.categories}
                or self.comparable > self.matched or bool(skus) != bool(self.comparable)
                or len(skus) > min(self.comparable, search.limit)
                or len(set(skus)) != len(skus) or sorted(self.rankedSkus) != sorted(skus)
                or any(g.model.category != category for g in self.groups)):
            return False
        return search.policy != "none" or len(skus) == min(self.comparable, search.limit)


def can_rank(shop, search):
    ctx = shop.context
    needs = ctx.requirements
    if not (shop.client is not None and shop.attributes.enabled and ctx.category and search.rank_quote
            and os.getenv("SALEGENT_CATALOG_RANKING", "true").lower() == "true"):
        return False
    if (search.inspect_only or search.alternatives or ctx.excluded_skus
            or needs.get("software") or needs.get("also_required")):
        return False
    # 文本比较还需按 Agent 的大小写、前缀和枚举语义复核，不能先截断。
    if search.policy == "brand":
        # Java 的 ROOT 小写与 Python casefold 对个别品牌有不同分组语义。
        for brand in shop.attributes.schema_for(ctx.category).get("brands", []):
            normalized = unicodedata.normalize("NFKC", brand)
            if normalized.casefold() != normalized.lower():
                return False
    fields = shop.attributes.fields(ctx.category)
    return all(fields.get(f["field"], {}).get("dataType") in NUMERIC for f in needs.get("filters", []))


def unavailable(reason):
    obs.event("store_ranking", outcome=reason)
    return Feedback("unavailable", "store_unavailable",
                    dict(retry=False, guidance="本次未能核实完整排名。请稍后重试，不得推断无货或展示部分结果。"))


async def fetch(shop, search):
    if not can_rank(shop, search):
        return None
    ctx = shop.context
    body = dict(category=ctx.category, filters=ctx.requirements.get("filters", []),
                brand=ctx.requirements.get("brand"), preferences=ctx.requirements["preferences"],
                budgetFen=None if ctx.budget is None else ctx.budget * 100,
                diversity=search.policy, limit=search.limit)
    try:
        response = await shop.client.post("/api/user/product/ranking", json=body)
        if response.status_code in (404, 405):
            # 旧版商城仍支持完整分页，超时或数据异常时不放大负载。
            obs.event("store_ranking", outcome="legacy")
            return None
        response.raise_for_status()
        raw = response.json()
        if not isinstance(raw, dict) or raw.get("code") != 1:
            return unavailable("rejected")
        rank = StoreRanking.model_validate(raw.get("data"))
        if not rank.consistent(ctx.category, search):
            return unavailable("invalid")
        return rank
    except httpx.HTTPError:
        return unavailable("transport")
    except ValueError:
        return unavailable("invalid")
