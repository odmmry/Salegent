"""从空会话走三轮。商品目录和知识源为本地模拟，模型自主调工具，判分只在回复之后执行。"""

import argparse
import asyncio
import json
from pathlib import Path
import re
import sys
from unittest.mock import patch
from contextlib import nullcontext
import os

import httpx
from openai.types.chat import ChatCompletionMessage

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from evaluation.efficiency.cost import ARCHIVE, MODEL, api, b, batch, output, query, usage
from evaluation.decision.audit import normalized, solve
from app.shopping.schemas import Selection
from app.shopping import recompare, display_protocol
from app.tools import display
from app.tools.catalog import Shopping
from app.tools.orders import OrderTools
from app.session.context import ChatContext
from app.runtime.orchestration import run_agent_turn

KINDS = {
    "smart_watch": ("智能手表", "weight_g", "battery_mah"),
    "headphones": ("耳机", "weight_g", "battery_mah"),
    "monitor": ("显示器", "refresh_hz", "brightness_nit"),
    "power_bank": ("充电宝", "weight_g", "capacity_mah"),
}
FIELDS = {
    "weight_g": ("重量", "g"),
    "battery_mah": ("电池容量", "mAh"),
    "capacity_mah": ("标称容量", "mAh"),
    "refresh_hz": ("刷新率", "Hz"),
    "brightness_nit": ("亮度", "nit"),
}


def schemas():
    def field(k):
        label, unit = FIELDS[k]
        return dict(
            key=k,
            label=label,
            unit=unit,
            dataType="NUMBER",
            operators=["eq", "gt", "gte", "lt", "lte"],
            options=[],
        )

    return {
        cat: dict(id=cat, label=label, brands=[], fields=[field(k) for k in keys])
        for cat, (label, *keys) in KINDS.items()
    }


def snapshot(case, index):
    """判分只看用户要求的原两款，检索端另有新上架的第三款。"""
    if not index or "prices" not in case:
        return case
    prices = case["prices"][index - 1]
    if set(prices) != {x["sku"] for x in case["items"]} or case["distractor"]["sku"] in prices:
        raise ValueError("改价样本 SKU 不一致")
    return dict(case, items=[dict(x, price=prices[x["sku"]]) for x in case["items"]])


def storefront(case, index=0):
    items = snapshot(case, index)["items"]
    if index and "distractor" in case:
        items = [case["distractor"], *reversed(items)]
    return dict(
        groups=[
            dict(
                model=dict(name=i["name"], category=case["category"]),
                variants=[
                    dict(skuId=i["sku"], totalFen=100 * i["price"], attributes=i["specs"], available=7)
                ],
            )
            for i in items
        ]
    )


def conclusion(step):
    args = output(step["message"])
    if not args:
        return None
    try:
        return Selection.model_validate(args)
    except ValueError:
        return None


def matches(args, target):
    if not args or args.unknown:
        return False
    if target["kind"] == "none":
        return args.no_match and not args.comparison
    return bool(not args.no_match and args.comparison and args.comparison.sku == target.get("sku"))


def reason(args, target):
    if not matches(args, target):
        return False
    return target["kind"] == "none" or (args.comparison.field, args.comparison.direction) == (
        target["field"],
        target["direction"],
    )


def grade(case, index, data, steps, order, reads, ctx):
    target = case["turns"][index]
    items = {i["sku"]: i for i in snapshot(case, index)["items"]}
    shown = data["products"]
    skus = [p["sku"] for p in shown]
    issues = []
    if len(skus) != 2 or set(skus) != set(items):
        issues.append("cards")
    if index and (order != skus or order != ctx.recent):
        issues.append("order")
    if not reads:
        issues.append("read")
    for c in shown:
        item = items.get(c["sku"])
        if not item or (c["name"], c["specs"], c["yuan"], c["stock"], c["category"]) != (
            item["name"],
            item["specs"],
            item["price"],
            7,
            case["category"],
        ):
            issues.append("snapshot")
    if data["action"] or ctx.previews or ctx.preview_snapshot:
        issues.append("action")
    text = data["answer"]
    picks = [
        skus["一二".index(x)] if len(skus) == 2 else "invalid"
        for x in re.findall("建议选第([一二])款", text)
    ]
    calls = [
        s
        for s in steps
        if any(c["function"]["name"] == "show_products" for c in s["message"].get("tool_calls", []))
    ]
    first, last = (conclusion(calls[0]), conclusion(calls[-1])) if calls else (None, None)
    claimed = [p for p in picks if p != target.get("sku")]
    if target["kind"] == "show":
        if picks or (last and (last.no_match or last.comparison)):
            issues.append("unsolicited")
    elif target["kind"] == "none":
        if picks or not matches(last, target) or "两款都不满足全部硬性条件" not in text:
            issues.append("no_match")
    else:
        if picks != [target["sku"]] or not reason(last, target):
            issues.append("decision")
        field = target["field"]
        for pos, sku in enumerate(skus, 1):
            if sku not in items:
                continue
            item = items[sku]
            if field == "price":
                value = f"价格 {item['price']:,.2f}元"
            else:
                label, unit = FIELDS[field]
                value = f"{label} {item['specs'][field]}{unit}"
            ref = dict(sku=sku, field=field, ref=f"product_{pos}.{field}", display=value)
            lines = [s for s in text.splitlines() if s.startswith(item["name"] + "，")]
            if (
                ref not in data.get("fact_refs", [])
                or len(lines) != 1
                or value not in lines[0].removesuffix("。").split("，")
            ):
                issues.append("evidence")
    return dict(
        errors=sorted(set(issues)),
        first=matches(first, target) if index else None,
        first_reason=reason(first, target) if index else None,
        wrong=bool(claimed),
        skus=skus,
        picks=picks,
        reads=reads,
        stop=data["stop_reason"],
        tools=data["tools"],
        answer=api.digest(text),
    )


async def one(job, saved, session):
    case = job["case"]
    fingerprint = api.digest([case, job["arm"], MODEL])
    if saved and (saved["protocol"] != fingerprint or len(saved["turns"]) != 3):
        raise ValueError("会话样本不匹配")
    ctx = ChatContext()
    turns = []
    reads = 0

    def serve(req):
        nonlocal reads
        if req.method != "GET" or req.url.path != "/api/user/product/storefront" or req.url.query:
            raise ValueError("禁止访问目录外的接口")
        reads += 1
        return httpx.Response(200, json=dict(code=1, data=storefront(case, index)))

    transport = httpx.MockTransport(serve)
    async with httpx.AsyncClient(base_url="https://synthetic.invalid", transport=transport) as http:
        for index, turn in enumerate(case["turns"]):
            steps = []
            reads = 0
            old = saved["turns"][index] if saved else None

            async def complete(messages, tools):
                if len(steps) >= 4:
                    raise ValueError("超出单轮预算")
                options = api.tool_options(MODEL, tools)
                options.pop("extra_body", None)
                body = dict(
                    model=MODEL,
                    messages=messages,
                    temperature=0,
                    thinking={"type": "disabled"},
                    max_tokens=1024,
                    **options,
                )
                signature = api.digest(body)
                if old:
                    rec = old["steps"][len(steps)]
                    if rec["input"] != signature:
                        raise ValueError(f"请求变化 {job['id']} 第{index + 1}轮第{len(steps) + 1}步")
                else:
                    rec = dict(input=signature, **await query(session, body))
                steps.append(rec)
                return ChatCompletionMessage.model_validate(rec["message"])

            shop = Shopping(http, False, None, list(ctx.recent))
            shop.attributes.schemas = schemas()
            shop.group_decisions = False  # 复现当时的工具菜单与提示
            shop.compact_display = job["arm"] == "compact"
            shop.refresh_existing_pair = job["arm"] != "full"
            data = await run_agent_turn(
                turn["q"],
                OrderTools(None, transport=transport),
                complete,
                context=ctx,
                shopping=shop,
                seconds=120,
            )
            if len(steps) != data["model_calls"] or not steps:
                raise ValueError("无有效请求记录")
            if not index:
                order = [p["sku"] for p in data["products"]]
            result = grade(case, index, data, steps, order, reads, ctx)
            if old and (len(steps) != len(old["steps"]) or result != old["result"]):
                raise ValueError("结果变化 " + job["id"])
            turns.append(dict(steps=steps, result=result))
            ctx.remember(turn["q"], data)
    return dict(id=job["id"], protocol=fingerprint, turns=turns)


def jobs(split, arms):
    cases = b.read(HERE / (split + ".jsonl"))
    if len(cases) != ({"dev": 4, "final": 12, "confirm": 8, "liveprice": 4, "pricecheck": 4}[split]) or len(
        {x["id"] for x in cases}
    ) != len(cases):
        raise ValueError("脚本不完整")
    return [
        dict(id=case["id"] + "-" + arm, case=case, arm=arm)
        for i, case in enumerate(cases)
        for arm in arms[:: (-1 if i % 2 else 1)]
    ]


def inspect_rules(job, row, submission=-1):
    """独立参考规则只在所有轮次结束后读取，不进入请求构造或会话记忆。"""
    outcomes = []
    case = job["case"]
    for ref, target, t in zip(job["rules"], case["turns"][1:], row["turns"][1:], strict=True):
        expected = target.get("sku", "none")
        items = snapshot(case, len(outcomes) + 1)["items"]
        cards = {c["sku"]: dict(price=c["price"], **c["specs"]) for c in items}
        if solve(cards, ref) != expected or solve(dict(reversed(list(cards.items()))), ref) != expected:
            raise ValueError("参考规则无法重算 " + job["id"])
        calls = [
            s
            for s in t["steps"]
            if any(c["function"]["name"] == "show_products" for c in s["message"].get("tool_calls", []))
        ]
        choice = conclusion(calls[submission]) if calls else None
        plan = choice.plan.model_dump() if choice and choice.plan else None
        outcomes.append(normalized(plan) == normalized(ref))
    return outcomes


def report(tasks, rows):
    out = {}
    for arm in sorted({j["arm"] for j in tasks}):
        group = [(j, row) for j, row in zip(tasks, rows, strict=True) if j["arm"] == arm]
        results = {
            j["id"].split("-")[0] + f"-{i + 1}": turn["result"]
            for j, row in group
            for i, turn in enumerate(row["turns"])
        }
        steps = [s for _, r in group for t in r["turns"] for s in t["steps"]]
        exact = {
            j["case"]["id"] + f"-{i}": ok for j, r in group for i, ok in enumerate(inspect_rules(j, r), 2)
        }
        initial = {
            j["case"]["id"] + f"-{i}": ok
            for j, r in group
            for i, ok in enumerate(inspect_rules(j, r, submission=0), 2)
        }
        strict = {key: ok and not results[key]["errors"] for key, ok in exact.items()}
        out[arm] = dict(
            first_with_rules=sum(ok and results[k]["first_reason"] for k, ok in initial.items()),
            exact=sum(exact.values()),
            strict=sum(strict.values()),
            rule_misses=[key for key, ok in exact.items() if not ok],
            strict_dialogues=sum(
                all(strict[j["case"]["id"] + f"-{i}"] for i in [2, 3])
                and not r["turns"][0]["result"]["errors"]
                for j, r in group
            ),
            dialogues=len(group),
            all_ok=sum(all(not t["result"]["errors"] for t in r["turns"]) for _, r in group),
            first=sum(t["first"] is True for t in results.values()),
            first_reason=sum(t["first_reason"] is True for t in results.values()),
            visible=sum(not t["errors"] for t in results.values() if t["first"] is not None),
            wrong=sum(t["wrong"] for t in results.values()),
            actions=sum("action" in t["errors"] for t in results.values()),
            calls=len(steps),
            usage=usage(steps),
            misses={key: r["errors"] for key, r in results.items() if r["errors"]},
        )
    if "full" in out and len(out) > 1:
        paired = {
            arm: {
                j["case"]["id"] + f"-{i}": t["result"]
                for j, r in zip(tasks, rows)
                if j["arm"] == arm
                for i, t in enumerate(r["turns"], 1)
            }
            for arm in out
        }
        for arm, by_id in paired.items():
            if arm == "full":
                continue
            base = paired["full"]
            out[arm]["lost"] = {
                key: [k for k in base if evaluate(base[k]) and not evaluate(by_id[k])]
                for key, evaluate in dict(
                    first=lambda r: r["first"],
                    reason=lambda r: r["first_reason"],
                    visible=lambda r: not r["errors"],
                ).items()
            }
    return out


async def run(split, path, live=False, arms=("full", "compact")):
    # 第一轮存档保留修复前的顺序表达覆盖范围和工具分流策略。
    early = split in ("dev", "final")
    actual = {"retest": "final", "repeat": "confirm", "repair": "liveprice"}.get(split, split)
    if split == "repeat":
        arms = ("route", "compact", "full")
    tasks = jobs(actual, arms)
    with (
        patch.object(display, "price_checks", return_value={}) if split == "liveprice" else nullcontext(),
        patch.object(recompare, "_ORDER", re.compile("原序|原顺|顺序|次序|顺位|按.{0,6}先后"))
        if early
        else nullcontext(),
        patch.object(display_protocol, "multiple_quantities", lambda _: False) if early else nullcontext(),
        patch.dict(os.environ, SALEGENT_BOUNDED_CATALOG="false", SALEGENT_SKILL_MODE="static"),
        patch.object(api.knowledge, "support", return_value=[]),
        patch.object(api.knowledge, "search", side_effect=api.knowledge.KnowledgeUnavailable("offline")),
        patch.object(api.Research, "lookup", return_value=dict(evidence=[], limits=["无相关实测"])),
    ):
        rows = await batch(tasks, path, one, live)
    refs = {r["id"]: r["branches"] for r in b.read(HERE / (actual + ".rules.jsonl"))}
    if set(refs) != {j["case"]["id"] for j in tasks}:
        raise ValueError("规则缺失或多余")
    return report([dict(j, rules=refs[j["case"]["id"]]) for j in tasks], rows)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "split",
        choices=["dev", "final", "retest", "confirm", "repeat", "liveprice", "repair", "pricecheck"],
    )
    p.add_argument("--arm", choices=["full", "compact", "route"])
    p.add_argument("--out", type=Path)
    p.add_argument("--live", action="store_true")
    args = p.parse_args()
    if args.live and not args.out:
        p.error("付费模式应指定独立路径")
    if args.arm and args.split == "repeat":
        p.error("重复试验固定三组")
    suffix = ".route.jsonl" if args.arm == "route" else ".turns.jsonl"
    print(
        json.dumps(
            asyncio.run(
                run(
                    args.split,
                    args.out or ARCHIVE / (args.split + suffix),
                    args.live,
                    (args.arm,) if args.arm else ("full", "compact"),
                )
            ),
            ensure_ascii=False,
            indent=2,
        )
    )
