"""按产品、年份、平台和接口检索厂商依据。查询与选购复用判定，不让模型编造来源。"""
import json
import re
import unicodedata
from pathlib import Path
from typing import Literal

from pydantic import Field

from app.infrastructure import observability as obs
from app.runtime.loop import Arguments
from app.shopping.compatibility import evaluate

EVIDENCE = json.loads((Path(__file__).resolve().parents[3] / "samples/compatibility-v1/evidence.json").read_text())
FEATURES = ("VBA", "AutoLISP", "Managed .NET", "ObjectARX", "JavaScript")


class Software(Arguments):
    product: str = Field(max_length=64, description="软件名，如 SOLIDWORKS、AutoCAD 或 AutoCAD LT。版本单列")
    year: int | None = Field(None, ge=1980, le=2100, description="用户给出的版本年份，不能猜")
    release: str | None = Field(None, max_length=30, description="非整数版本号，例如 R2026a；整数年份只用 year")
    feature: str | None = Field(None, max_length=80, description="仅当明确要求接口或插件时填。完整桌面应用留空。接口标准名 VBA、AutoLISP、Managed .NET、ObjectARX 或 JavaScript，不附加“接口”等后缀。未知插件保留原名")


class Inquiry(Software):
    product: str = Field(max_length=64, description="仅 AutoCAD 或 AutoCAD LT。其余软件的插件、工具箱查询请调用 search_guide")
    platform: Literal["Windows", "macOS", "Linux"] | None = Field(None, description="本机原生平台。Mac 对应 macOS")


def canonical(value):
    return " ".join(unicodedata.normalize("NFKC", value or "").split()).casefold()


def normalize(spec):
    """只合并已知同义写法。重复年份须与独立年份一致，不能丢掉 LT 或插件名。"""
    year = spec.get("year")
    product = canonical(spec.get("product"))
    if year:
        product = re.sub(rf" {year}(?= |$)", "", product, count=1)
    products = {"autocad": "AutoCAD", "autocad lt": "AutoCAD LT", "autocadlt": "AutoCAD LT"}
    names = {canonical(name): name for name in FEATURES}
    names.update({".net": "Managed .NET", "vba宏": "VBA", "vba 宏": "VBA"})
    feature = canonical(spec.get("feature"))
    stem = feature.removesuffix("接口").removesuffix(" api").strip()
    return products.get(product, product), year, names.get(stem, feature)


def check(spec, platform):
    """精确限定版本和功能。无记录、来源无效、相互矛盾时均不推断可用性。"""
    product, year, feature = normalize(spec)
    missing = [label for label, value in (("软件名称", product), ("版本年份", year), ("本机系统", platform),
                                        ("需要的接口或插件", feature)) if not value]
    if missing:
        return dict(status="CLARIFY", missing=missing, text="方便补充一下" + "、".join(missing) + "吗？我需要这些信息来核对本机兼容性。")
    req = dict(product=product, year=year, feature=feature, local=True)
    facts = [f for f in EVIDENCE["facts"] if f["source"] == "API"]
    status = evaluate(req, platform, facts)
    if (status not in ("BLOCKED", "INTERFACE_SUPPORTED") or feature not in FEATURES
            or not EVIDENCE["sources"].get("API", "").startswith("https://help.autodesk.com/")):
        return dict(status="UNKNOWN", text="当前资料无法核实这个版本、平台与功能组合。请先确认厂商支持说明或课程插件要求。")
    result = "不支持" if status == "BLOCKED" else "支持"
    return dict(status=status, product=product, year=year, feature=feature, platform=platform,
                text=f"{platform} 上的 {product} {year} {result} {feature} 接口。"
                     "此结论仅适用于原生桌面版接口，具体插件、授权和安装条件还需另行核对。",
                url=EVIDENCE["sources"]["API"], reviewed=EVIDENCE["api_reviewed_on"])


def lookup(spec, platform):
    result = check(spec, platform)
    fields = {}
    if result["status"] == "UNKNOWN":
        product, year, feature = normalize(spec)
        candidates = [f for f in EVIDENCE["facts"] if f["source"] == "API"]
        for key, value in (("product", product), ("year", year), ("platform", platform), ("feature", feature)):
            candidates = [f for f in candidates if f[key] == value]
            if not candidates:
                fields["field"] = key
                break
        else:
            fields["field"] = "source"
    obs.event("software_checked", verdict=result["status"], cited=bool(result.get("url")), **fields)
    return result


def is_interface(spec):
    """只有明确指定了接口或插件，才需要接口支持表。兼容旧会话里把客户端写入 feature 的情况。"""
    return canonical(spec.get("feature")) not in {
        "", "完整版", "桌面版", "桌面客户端", "完整客户端", "完整桌面客户端", "原生客户端", "建模",
    }


def application_candidates(spec, candidates):
    """按本地厂商资料中已整理的必要条件初筛。满足门槛仍不等于整机通过认证。"""
    from app.rag.guide_index import GUIDES, DOCS
    product, year, _ = normalize(spec)
    release = canonical(spec.get("release") or str(year or ""))
    matches = [g for g in GUIDES if canonical(g["product"]) == canonical(product)
               and canonical(g["release"]) == release and g.get("native_filter")]
    if len(matches) != 1:
        return candidates, [], "软件版本与本机兼容性"
    rule = matches[0]["native_filter"]
    evidence = [dict(DOCS[key], id=key, status="REFERENCE") for key in rule["sources"]]

    def eligible(attrs):
        os_name = canonical(attrs.get("os"))
        ram = attrs.get("ram_gb")
        return (any((os_name + " ").startswith(canonical(os) + " ") for os in rule["os"])
                and str(ram).isdecimal() and int(ram) >= rule["min_ram_gb"])

    accepted = {key: c for key, c in candidates.items() if eligible(c["specs"])}
    return accepted, evidence, rule["pending"]


def joint_requirements(specs, candidates, *, previous=(), previous_gap=None):
    """独立核对每项软件后取交集。即使交集为空，也保留每项的证据和未知项。"""
    accepted = set(candidates)
    evidence, gaps, checks = [], [], []
    for index, spec in enumerate(specs):
        label = " ".join(str(spec[k]) for k in ("product","year","release","feature") if spec.get(k))
        if is_interface(spec):
            platforms = {sku:str(c["specs"].get("os") or "").partition(" ")[0] for sku,c in candidates.items()}
            verified = {os:lookup(spec,os) for os in sorted(set(platforms.values()))}
            subset = {sku for sku,os in platforms.items() if verified[os]["status"] == "INTERFACE_SUPPORTED"}
            evidence.extend(verified.values())
            gap = label + " 的接口支持"
            if not subset and not (previous and previous[index]["candidates"]) and (
                    gap in (previous_gap or "").split("；") or any(f["status"] in ("UNKNOWN","CLARIFY") for f in verified.values())):
                gaps.append(gap)
        else:
            subset, docs, gap = application_candidates(spec,candidates)
            evidence.extend(docs)
            if gap:
                gaps.append(f"{label} 的{gap}")
        accepted.intersection_update(subset)
        count = len(subset) + (previous[index]["candidates"] if previous else 0)
        checks.append(dict(requirement=label, candidates=count, verified_filter=bool(
            count if is_interface(spec) else docs)))
    obs.event("joint_checked", requirements=len(specs), remaining=len(accepted), gaps=len(gaps))
    return ({k:v for k,v in candidates.items() if k in accepted}, evidence,
            "；".join(gaps) or None, checks)
