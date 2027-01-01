"""品类属性工具。模型只能选择目录公布的条件，匹配和分页都由商城完成。"""
import json
import math
import os
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

import httpx
from pydantic import Field

from app.shopping.values import NUMERIC
from app.shopping.shortlist import brand_key
from app.runtime.loop import Arguments, Feedback, Stop

Code = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,47}$")]
Option = Annotated[str, Field(min_length=1, max_length=200)]


class Preference(Arguments):
    field: Code
    direction: Literal["min", "max"]


@lru_cache(maxsize=1)
def file_schemas():
    """离线文件目录沿用同一份商品定义，只有 MySQL 模式向商城读取动态类型。"""
    data = json.loads((Path(__file__).resolve().parents[3]/"samples/catalog-v1/store.json").read_text())
    result = {}
    for category in data["categories"]:
        fields = []
        for f in data["templates"][category["template"]]["fields"]:
            if not f["filterable"]:
                continue
            kind = f.get("dataType", "STRING")
            ops = ["eq","gt","gte","lt","lte"] if kind in NUMERIC else {
                "BOOLEAN":["eq"], "ENUM":["eq","in"],
                "STRING":["eq","contains","starts_with","not_starts_with"]}[kind]
            fields.append(dict(f, dataType=kind, options=f.get("options", []), operators=ops,
                               unit="GB" if kind=="CAPACITY" else f.get("unit", "")))
        brands = sorted({m["brand"] for m in data["models"] if m["category"] == category["id"] and m.get("brand")})
        result[category["id"]] = dict(id=category["id"], label=category["label"], fields=fields, brands=brands)
    return result


class SchemaRequest(Arguments):
    category: str | None = Field(None, max_length=60, description="品类名称或 ID，如智能手表。不确定时省略查看品类清单")


class AttributeFilter(Arguments):
    field: Code
    operator: Literal["eq", "gt", "gte", "lt", "lte", "contains", "in", "starts_with", "not_starts_with"]
    value: bool | int | float | Option | Annotated[list[Option], Field(min_length=1, max_length=32)]


def valid(field, condition):
    if not field or condition["operator"] not in field["operators"]:
        return False
    value, kind = condition["value"], field["dataType"]
    if kind == "BOOLEAN":
        return type(value) is bool
    if kind in NUMERIC:
        return (type(value) in (int, float) and abs(value)<1_000_000_000 and math.isfinite(value)
                and Decimal(str(value)).normalize().as_tuple().exponent >= -6
                and (kind != "INTEGER" or value == int(value)))
    if kind == "ENUM":
        if condition["operator"] == "in":
            return isinstance(value, list) and all(x in field["options"] for x in value)
        return isinstance(value, str) and value in field["options"]
    return isinstance(value, str) and bool(value.strip())


def merge_filters(old, args):
    """每个字段独立替换，同次提交的上下界同时保留，未提及的其他字段不变。"""
    changes = [f.model_dump() for f in args.filters or []]
    replaced = {f["field"] for f in changes} | set(args.remove_filters or [])
    return [f for f in old if f["field"] not in replaced] + changes


class ProductAttributes:
    """动态属性按请求缓存，文件模式从样本模板读取相同协议的定义。"""
    def __init__(self, shop):
        self.shop = shop
        self.schemas = {} if self.enabled else file_schemas()

    @property
    def enabled(self):
        return os.getenv("SALEGENT_BOUNDED_CATALOG") == "true"

    def schema_for(self, category):
        if category is None and not self.enabled:
            return next(iter(self.schemas.values()), {})
        return self.schemas.get(category, {})

    def fields(self, category):
        return {f["key"]:f for f in self.schema_for(category).get("fields",[])}

    async def describe(self, args: SchemaRequest):
        if not self.schemas:
            rows = await self.shop.read("product/schema")
            if not isinstance(rows, list):
                return Feedback("unavailable", "store_unavailable", dict(guidance="暂时无法核实属性，请勿猜测。"))
            self.schemas = {r["id"]: r for r in rows}
        matches = [r for r in self.schemas.values() if args.category and args.category in (r["id"], r["label"])]
        if len(matches) == 1:
            return matches[0]
        if args.category:
            partial = [r for r in self.schemas.values() if len(args.category)>=2 and r["label"].startswith(args.category)]
            if len(partial)==1:
                return partial[0]
        choices = [{"id":r["id"], "label":r["label"]} for r in self.schemas.values()]
        if not args.category:
            return {"categories":choices}
        # 目录俗称未命中时保留歧义，让模型对照用户原话，不用模糊相似度强行选品类。
        # 小目录可同时返回有界的可排序字段，免去再猜一个品类名的模型往返。
        facts = dict(available=choices)
        if len(choices) <= 8:
            facts["sortable"] = {
                r["id"]: [f["key"] for f in r["fields"] if f["dataType"] in NUMERIC][:12]
                for r in self.schemas.values()
            }
            facts["guidance"] = ("对照用户原话，品类明确且只需预算和排序时直接调用 catalog，"
                                 "用 available 中的 id 和 sortable 中的字段或 price。"
                                 "其他规格查对应 id 的详细定义。品类不明确就询问。")
        return Feedback("clarify","category_unknown", facts)

    async def validate(self, category, filters):
        """同时验证上下界、品类和类型。失败时调用方保留上轮完整条件。"""
        for key in {c["field"] for c in filters}:
            comparisons = [c for c in filters if c["field"]==key]
            if len(comparisons)>1:
                lower = [c for c in comparisons if c["operator"] in ("gte","gt")]
                upper = [c for c in comparisons if c["operator"] in ("lte","lt")]
                if len(comparisons)!=2 or len(lower)!=1 or len(upper)!=1:
                    return Feedback("clarify","invalid_filters",dict(guidance="单个属性只能给一项或一组上下界。"))
                lo,hi = lower[0]["value"],upper[0]["value"]
                if (not all(type(v) in (float,int) for v in (lo,hi)) or lo>hi or
                    (lo==hi and (lower[0]["operator"]=="gt" or upper[0]["operator"]=="lt"))):
                    return Feedback("clarify","invalid_filters",dict(guidance="请核对范围上下限，原条件已保留。"))
        if not category and not self.enabled and all(
            all(valid({f["key"]:f for f in row["fields"]}.get(c["field"]), c) for c in filters)
            for row in self.schemas.values()
        ) and len(filters)<=12:
            return None
        if not category or len(filters)>12:
            return Feedback("clarify","invalid_filters",dict(guidance="请先明确单个品类，最多使用 12 个条件。"))
        schema = await self.describe(SchemaRequest(category=category))
        if isinstance(schema, Feedback):
            return schema
        fields = {f["key"]:f for f in schema["fields"]}
        if any(not valid(fields.get(c["field"]), c) for c in filters):
            return Feedback("clarify", "invalid_filters", dict(schema=schema,
                guidance="请按目录的字段、类型、单位和操作符修正条件。无法校验的要求须向用户说明，不可自行忽略。"))
        return schema["id"]

    async def resolve_brand(self, category, value):
        """将用户明确限定的单一品牌绑定到目录原值。无法唯一匹配时不覆盖会话。"""
        schema = await self.describe(SchemaRequest(category=category))
        if isinstance(schema, Feedback):
            return schema
        rows = [schema] if category else self.schemas.values()
        brands = sorted({brand for row in rows for brand in row.get("brands", []) if brand})
        matches = [brand for brand in brands if brand_key(brand) == brand_key(value)]
        if value in brands:
            return value
        if len(matches) == 1:
            return matches[0]
        return Feedback("clarify", "invalid_filters", dict(available_brands=brands[:30],
            guidance="请使用目录品牌原名。无法对应时询问用户，不得擅自换品牌或去掉品牌限制。"))

    async def validate_preferences(self, category, preferences):
        """价格是公共字段，其余偏好必须来自当前品类公布的可比较属性。"""
        keys = [p["field"] for p in preferences]
        allowed = {"price"}
        if category:
            schema = await self.describe(SchemaRequest(category=category))
            if isinstance(schema, Feedback):
                return schema
            allowed.update(f["key"] for f in schema["fields"] if f["dataType"] in NUMERIC)
        if len(set(keys)) != len(keys) or not set(keys) <= allowed:
            return Feedback("clarify", "invalid_filters", dict(available=sorted(allowed),
                guidance="偏好只可使用价格 price 或当前品类的数字、容量字段，每项一次。无法量化的偏好写入 prefer。"))

    async def search(self, *, sku=None, relax=False, after=None):
        """一次只读一页。单配置复查不按预算隐藏涨价，仍由购买预览核实。"""
        ctx = self.shop.context
        query = dict(category=ctx.category, filters=ctx.requirements.get("filters", []))
        if ctx.requirements.get("brand"):
            query["brand"] = ctx.requirements["brand"]
        if after:
            query["after"] = after
        if relax:
            query["filters"] = [f for f in query["filters"] if f["operator"] not in ("gte","lte")]
        elif sku:
            query["ids"] = [sku]
        elif ctx.budget is not None:
            query["budgetFen"] = ctx.budget * 100
        try:
            response = await self.shop.client.post("/api/user/product/search", json=query)
            if response.status_code == 400:
                return Feedback("clarify","invalid_filters",dict(guidance="条件未通过商城校验，请核对品类、比较值和单位。"))
            response.raise_for_status()
            body = response.json()
            if body.get("code") != 1 or not isinstance(body.get("data"), dict):
                return Stop("unavailable")
            return body["data"]
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            return Stop("unavailable")
