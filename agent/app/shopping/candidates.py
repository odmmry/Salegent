"""查询商城分页数据，检查资格，构建候选池与放宽条件的试算集合。"""

from urllib.parse import urlencode

from app.shopping.filters import violations
from app.shopping.software import (
    application_candidates,
    is_interface,
    joint_requirements,
    lookup,
)


async def catalog_page(shop, inspect, after=None):
    """硬条件下推到商城。常规查询延续 SKU 游标，复核只读之前展示的配置。"""
    if not shop.attributes.enabled:
        return await shop.read("product/storefront")
    if not inspect and shop.context.requirements.get("filters"):
        return await shop.attributes.search(after=after)
    query = {}
    if inspect:
        ids = list(dict.fromkeys([*shop.recent, *(c["sku"] for c in shop.context.inspected)]))
        if shop.page and shop.page.sku:
            ids.insert(0, shop.page.sku)
        if not ids:
            return dict(groups=[], categories=[])
        query["ids"] = ids[:64]
    else:
        if shop.context.category:
            query["category"] = shop.context.category
        if shop.context.requirements.get("brand"):
            query["brand"] = shop.context.requirements["brand"]
        if shop.context.budget is not None:
            query["budgetFen"] = shop.context.budget * 100
        if after:
            query["after"] = after
    return await shop.read("product/candidates" + ("?" + urlencode(query, doseq=True) if query else ""))


async def relaxation_candidates(shop, needs, alternatives):
    """独立试算。未读取完整结果时不生成声称改动最小的方案。"""
    category = shop.context.category
    near, cursors = {}, set()
    after = None
    while True:
        page = await shop.attributes.search(relax=True, after=after)
        if not isinstance(page, dict):
            return {}
        for group in page["groups"]:
            model = group["model"]
            if needs.get("brand") and model.get("brand") != needs["brand"]:
                continue
            if (category and model["category"] != category) or (
                alternatives and model.get("id") in shop.context.seen
            ):
                continue
            fields = shop.attributes.fields(model["category"])
            for variant in group["variants"]:
                sku = variant["skuId"]
                if variant["available"] <= 0 or sku in shop.context.excluded_skus:
                    continue
                delta = violations(needs, variant, fields)
                if delta:
                    near[sku] = delta, variant["attributes"]
        after = page.get("next")
        if not after:
            return near
        if after in cursors or not page["groups"]:
            return {}
        cursors.add(after)


def _eligible_page(shop, data, args, needs, near):
    """资格判断必须早于截取候选，后页的软件兼容配置也有机会入选。"""
    category = None if args.inspect_only else shop.context.category
    products, models, excluded = {}, {}, 0
    inspected = {c["sku"] for c in shop.context.inspected}
    for group in data["groups"]:
        model = group["model"]
        fields = shop.attributes.fields(model["category"])
        model_id = model.get("id") or model["name"]
        if not args.inspect_only and needs.get("brand") and model.get("brand") != needs["brand"]:
            continue
        if category and model["category"] != category:
            continue
        if args.alternatives and model_id in shop.context.seen:
            excluded += 1
            continue
        for v in group["variants"]:
            if (
                args.inspect_only
                and v["skuId"] not in shop.recent
                and v["skuId"] not in inspected
                and (not shop.page or shop.page.sku != v["skuId"])
            ):
                continue
            if not args.inspect_only and v["skuId"] in shop.context.excluded_skus:
                continue
            if not args.inspect_only:
                if v["available"] <= 0:
                    continue
                delta = violations(needs, v, fields)
                if delta is None:
                    continue
                if delta:
                    near[v["skuId"]] = (delta, v["attributes"])
                    continue
            models[v["skuId"]] = model_id
            products[v["skuId"]] = dict(
                **({"content_version": model["contentVersion"]} if model.get("contentVersion") else {}),
                sku=v["skuId"],
                name=model["name"],
                brand=model.get("brand"),
                category=model["category"],
                yuan=v["totalFen"] / 100,
                stock=v["available"],
                specs=v["attributes"],
            )
    before = len(products)
    if not before or args.inspect_only:
        return products, models, before, excluded
    spec, extra = needs.get("software"), needs.get("also_required")
    evidence = []
    if extra:
        specs = ([spec] if spec else []) + extra
        products, evidence, shop.app_gap, shop.checks = joint_requirements(
            specs, products, previous=shop.checks, previous_gap=shop.app_gap
        )
    elif spec and not is_interface(spec):
        products, evidence, shop.app_gap = application_candidates(spec, products)
    elif spec:
        platforms = {sku: str(c["specs"].get("os") or "").partition(" ")[0] for sku, c in products.items()}
        verdicts = {os: lookup(spec, os) for os in sorted(set(platforms.values()))}
        evidence = list(verdicts.values())
        products = {
            sku: c
            for sku, c in products.items()
            if verdicts[platforms[sku]]["status"] == "INTERFACE_SUPPORTED"
        }
    for fact in evidence:
        if fact not in shop.evidence:
            shop.evidence.append(fact)
    return products, models, before, excluded


async def collect(shop, first, args, pool, needs, near):
    """逐页合并各路榜单。只把最终入选的配置交给模型，页数不决定排名。"""
    data, cursors = first, set()
    before = excluded = 0
    while True:
        products, models, count, skipped = _eligible_page(shop, data, args, needs, near)
        before += count
        excluded += skipped
        pool.add(products, models)
        cursor = data.get("next")
        if not cursor or args.inspect_only:
            return before, excluded, len(cursors) + 1
        if cursor in cursors or not data["groups"]:
            return None
        cursors.add(cursor)
        data = await catalog_page(shop, False, cursor)
        if not isinstance(data, dict):
            return None
