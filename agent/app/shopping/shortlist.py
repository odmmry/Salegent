"""硬条件通过后逐页保留候选。每路按本轮策略保留组代表，另留配置补位。"""
from collections import defaultdict
from itertools import chain, zip_longest
import re
import unicodedata
from typing import Literal

from app.shopping.values import NUMERIC, numeric

LIMIT = 24
Diversity = Literal["spu", "brand", "none"]


def brand_key(value):
    """忽略大小写、全半角和多余空白。保留标点，不根据型号猜品牌。"""
    return " ".join(unicodedata.normalize("NFKC", value or "").casefold().split())


def group_key(mode: Diversity, sku, model, product):
    """候选合并与最终展示共用。未知品牌不能用作不同品牌的证据。"""
    if mode == "brand":
        return brand_key(product.get("brand")) or None
    return model if mode == "spu" else sku


def normalize(text):
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", unicodedata.normalize("NFKC", text).casefold())


class _Lane:
    """各页的前 K 名足以求全局前 K。分组榜先取每组最佳配置再截断。"""
    def __init__(self):
        self.variants = []
        self.groups = []

    def merge(self, batch, limit, mode):
        # 行依次为排序键、SKU、SPU、商品。SKU 作为平分时的稳定顺序。
        self.variants = sorted(self.variants + batch, key=lambda r: r[:2])[:limit]
        if mode == "none":
            return
        best = {}
        for row in sorted(self.groups + batch, key=lambda r: r[:2]):
            key = group_key(mode, *row[1:])
            if key is None:
                continue
            best.setdefault(key, row)
            if len(best) == limit:
                break
        self.groups = list(best.values())


def _interleave(streams):
    for row in zip_longest(*streams):
        yield from (entry for entry in row if entry is not None)


class RankedPool:
    """明确排序时，按顾客指定的字段依次比较。每页合并后只保留前 K 个组代表。"""

    def __init__(self, fields, preferences, *, limit, diversity: Diversity):
        if not preferences:
            raise ValueError("排序必须指定比较依据")
        self.fields = {**fields, "price": {"label": "价格", "unit": "元"}}
        self.keys = [(p["field"], p["direction"]) for p in preferences]
        self.limit, self.diversity = limit, diversity
        self.matched = self.comparable = 0
        self.lane = _Lane()

    def add(self, products, models):
        batch = []
        for sku, item in products.items():
            self.matched += 1
            if group_key(self.diversity, sku, models[sku], item) is None:
                continue
            order = []
            for field, direction in self.keys:
                value = (item["yuan"] if field == "price"
                         else numeric(item["specs"].get(field), self.fields[field]["dataType"]))
                if value is None:
                    break
                order.append(value if direction == "min" else -value)
            else:
                self.comparable += 1
                batch.append((tuple(order), sku, models[sku], item))
        self.lane.merge(batch, self.limit, self.diversity)

    def finish(self):
        rows = self.lane.variants if self.diversity == "none" else self.lane.groups
        return ({sku: item for _, sku, _, item in rows}, {sku: model for _, sku, model, _ in rows})

    def receipt(self, pages):
        return dict(matched=self.matched, comparable=self.comparable, pages=pages,
                    requested=self.limit, diversity=self.diversity,
                    by=[dict(field=k, label=self.fields[k]["label"], direction=d) for k, d in self.keys])


class CandidatePool:
    """默认从价格和数值属性两端轮取。顾客明确表达偏好时，另保留按偏好顺序比较的候选。"""
    def __init__(self, question, recent, metadata, preferences=(), *, limit=LIMIT, diversity: Diversity="spu"):
        self.utterance = normalize(question)
        self.terms = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]{2,}", question.casefold())
        self.recent = set(recent)
        self.fields = {key: [(f["key"], f["dataType"]) for f in schema["fields"]
                             if f["dataType"] in NUMERIC] for key, schema in (metadata or {}).items()}
        self.preferences = [(p["field"], 1 if p["direction"] == "min" else -1) for p in preferences]
        self.diversity = diversity
        self.limit = limit
        self.matched = 0
        self.lanes = defaultdict(_Lane)
        self.small = {}
        self.bounds = {}

    def _values(self, item):
        values = {key: numeric(item["specs"].get(key), kind)
                  for key, kind in self.fields.get(item["category"], [])}
        values["price"] = item["yuan"]
        return values

    def _preference(self, values):
        # 各量纲按顺序比较。未知排在已知之后，绝不因偏好缺失而判定不合格。
        return tuple((values.get(key) is None, sign * (values.get(key) or 0))
                     for key, sign in self.preferences)

    def add(self, products, models):
        batch = defaultdict(list)
        for sku, item in products.items():
            self.matched += 1
            if self.matched <= self.limit:
                self.small[sku] = (item, models[sku])
            name = normalize(item["name"])
            specs = item["specs"]
            text = name + normalize(item.get("brand") or "") + normalize(" ".join(str(v) for v in specs.values()))
            hits = sum(len(term) for term in self.terms if term in text)
            named = len(name) if name and name in self.utterance else 0
            relevance = (-named, -hits, sku not in self.recent)
            category = item["category"]
            values = self._values(item)
            pref = self._preference(values)
            tail = (sku, models[sku], item)
            if named:
                batch["named"].append(((relevance, pref), *tail))
            if pref and any(not missing for missing, _ in pref):
                batch["preferred"].append(((pref, relevance), *tail))
            for field, value in values.items():
                if value is None:
                    continue
                axis = ("", "price") if field == "price" else (category, field)
                lo, hi = self.bounds.get(axis, (value, value))
                self.bounds[axis] = min(lo, value), max(hi, value)
                for sign in (1, -1):
                    batch[axis, sign].append(((relevance, sign * value, pref), *tail))
        for key, rows in batch.items():
            self.lanes[key].merge(rows, self.limit, self.diversity)

    def finish(self):
        if self.matched <= self.limit and not self.preferences:
            return {k:v[0] for k,v in self.small.items()}, {k:v[1] for k,v in self.small.items()}
        selected, models, seen = {}, {}, set()
        axes = [axis for axis,(lo,hi) in sorted(self.bounds.items()) if axis[0] == "" or lo != hi]
        # 不分组时直接按配置召回。其他模式先覆盖不同组，再用剩余 SKU 补足模型候选。
        for distinct in ((False,) if self.diversity == "none" else (True, False)):
            def rows(key):
                lane = self.lanes[key]
                return lane.groups if distinct else lane.variants
            defaults = _interleave([rows((axis, sign)) for axis in axes for sign in (1, -1)])
            for _, sku, model, item in chain(rows("named"), _interleave([rows("preferred"), defaults])):
                key = group_key(self.diversity, sku, model, item)
                if sku in selected or (distinct and key in seen):
                    continue
                selected[sku], models[sku] = item, model
                seen.add(key)
                if len(selected) == self.limit:
                    break
            if len(selected) == self.limit:
                break
        if self.preferences:
            named_skus = {row[1] for row in self.lanes["named"].variants}
            order = sorted(selected, key=lambda k: (k not in named_skus, self._preference(self._values(selected[k]))))
            selected = {k:selected[k] for k in order}
        return selected, models


def shortlist(products, models, question, recent, limit=LIMIT, *, metadata=None, preferences=(), diversity: Diversity="spu"):
    pool = CandidatePool(question, recent, metadata, preferences, limit=limit, diversity=diversity)
    pool.add(products, models)
    return pool.finish()[0]
