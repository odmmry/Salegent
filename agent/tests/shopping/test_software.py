"""合成商品只存在于内存，用固定边界检查选购、指代和接口证据。"""
from itertools import product
from unittest.mock import AsyncMock

import pytest

from app.shopping.software import EVIDENCE, check
from app.shopping.software import Inquiry
from app.shopping.schemas import Needs, Purchase, Search, Selection
from app.tools.catalog import Shopping

VBA = dict(product="AutoCAD", year=2026, feature="VBA")


@pytest.mark.parametrize("change,platform,status", [
    (dict(year=None), "Windows", "CLARIFY"),
    (dict(feature=None), "Windows", "CLARIFY"),
    ({}, None, "CLARIFY"),
    (dict(year=2025), "Windows", "UNKNOWN"),
    (dict(feature="LabDrawX"), "Windows", "UNKNOWN"),
    (dict(product="AutoCAD LT"), "Windows", "BLOCKED"),
    (dict(product="autocad ", feature=".NET"), "Windows", "INTERFACE_SUPPORTED"),
    (dict(feature="AutoLISP"), "macOS", "INTERFACE_SUPPORTED"),
    (dict(feature="ObjectARX"), "Linux", "UNKNOWN"),
])
def test_scope(change, platform, status):
    result = check({**VBA, **change}, platform)
    assert result["status"] == status
    assert bool(result.get("url")) == (status in ("BLOCKED", "INTERFACE_SUPPORTED"))


def test_conflict_or_bad_source_cannot_support_a_recommendation(monkeypatch):
    conflict = dict(VBA, platform="Windows", source="API", supported=False)
    original = EVIDENCE["facts"]
    monkeypatch.setitem(EVIDENCE, "facts", original + [conflict])
    assert check(VBA, "Windows")["status"] == "UNKNOWN"
    monkeypatch.setitem(EVIDENCE, "facts", original)
    monkeypatch.setitem(EVIDENCE["sources"], "API", "https://example.org/")
    assert check(VBA, "Windows")["status"] == "UNKNOWN"


def synthetic_groups():
    """2 个品类 × 3 档分价 × 2 档库存 × 3 种系统 × 3 种内存 × 3 种重量。"""
    groups = []
    for category in ("laptop", "desktop"):
        variants = []
        for fen, stock, os, ram, grams in product(
            (599999, 600000, 600001), (0, 1), ("Windows 11", "macOS", "Linux"),
            (8, 16, None), (1500, 1501, None)
        ):
            attrs = dict(os=os, ram_gb=ram, weight_g=grams)
            sku = f"{category}-{fen}-{stock}-{os}-{ram}-{grams}"
            variants.append(dict(skuId=sku, totalFen=fen, available=stock, attributes=attrs))
        groups.append(dict(model=dict(name=category, category=category), variants=variants))
    return groups


@pytest.mark.anyio
async def test_324_variants_and_requirement_changes():
    shop = Shopping(None, False, None, [])
    groups = synthetic_groups()
    assert sum(len(g["variants"]) for g in groups) == 324
    shop.read = AsyncMock(return_value=dict(groups=groups))
    await shop.catalog(Search(display_limit=1, category="laptop", budget_yuan=6000,
                              filters=[dict(field="ram_gb",operator="gte",value=16),dict(field="weight_g",operator="lte",value=1500)], software=VBA))
    assert set(shop.candidates) == {"laptop-599999-1-Windows 11-16-1500", "laptop-600000-1-Windows 11-16-1500"}
    assert {f["status"] for f in shop.evidence} == {"BLOCKED", "UNKNOWN", "INTERFACE_SUPPORTED"}
    await shop.catalog(Search(display_limit=1, clear=["software"], filters=[dict(field="os",operator="starts_with",value="macOS")]))
    assert not shop.evidence
    assert set(shop.candidates) == {"laptop-599999-1-macOS-16-1500", "laptop-600000-1-macOS-16-1500"}
    await shop.select(Selection(skus=list(shop.candidates)))
    assert len(shop.cards) == 1
    assert "software" not in shop.needs()
    await shop.inquire(Inquiry(**VBA, platform="macOS"))
    assert "software" not in shop.needs()


@pytest.mark.anyio
async def test_previous_card_cannot_bypass_a_new_hard_requirement():
    sku = "laptop-599999-1-macOS-16-1500"
    shop = Shopping(None, False, None, [sku])
    shop.read = AsyncMock(return_value=dict(groups=synthetic_groups()))
    await shop.update_needs(Needs(software=VBA))
    result = await shop.purchase(Purchase(position=1))
    assert result.reason == "clarify" and shop.evidence[0]["status"] == "BLOCKED"
    assert not shop.cards and not shop.context.previews and shop.action is None


@pytest.mark.parametrize("product, feature, status", [
    ("AutoCAD   LT 2026", "VBA 宏", "BLOCKED"),
    ("AutoCAD 2026 LT", "VBA 接口", "BLOCKED"),
    ("ＡｕｔｏＣＡＤ LT", "VBA API", "BLOCKED"),
    ("AutoCAD LT 2025", "VBA", "UNKNOWN"),
    ("AutoCAD LT", "VBA 第三方插件", "UNKNOWN"),
])
def test_exact_product_aliases(product, feature, status):
    assert check(dict(VBA, product=product, feature=feature), "Windows")["status"] == status
