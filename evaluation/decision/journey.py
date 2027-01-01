"""固定已有推荐和最近核价历史，只测下一轮。离线重放逐步核对模型输入指纹。"""

import argparse
import asyncio
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
from typing import NamedTuple
from unittest.mock import patch

import httpx
from openai.types.chat import ChatCompletionMessage

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT)]
from app.knowledge import client as knowledge
from app.model.client import tool_options
from app.runtime.orchestration import run_agent_turn
from app.session.context import ChatContext
from app.tools.catalog import Shopping
from app.tools.orders import OrderTools
from app.tools.research import Research
from evaluation.dialogue.outcome_checks import StoreReads, shopping_errors, stock_conflict

MODEL, ORIGIN = "deepseek-flash", "https://api.deepseek.com"
A, B = "JT-47", "JT-12"
ITEMS = {
    A: dict(name="松径 14", fen=496000, stock=3, specs=dict(ram_gb=16, weight_g=1480)),
    B: dict(name="云堤 14", fen=537000, stock=8, specs=dict(ram_gb=32, weight_g=1240)),
}


class Case(NamedTuple):
    id: str
    question: str
    kind: str
    target: str = ""
    fields: tuple = ()


CASES = (
    Case("J1", "刚看的那台先放一边。我要买最初列表里的第一款，给我加购确认卡。", "buy", A),
    Case("J2", "我要买刚才单独核过价和库存的那台，先让我确认配置。", "buy", B),
    Case(
        "J3", "本来想买第一台，现在先不买了。只给我看原来第一台的商品卡和现价。", "inspect", A, ("price",)
    ),
    Case(
        "J4", "刚才单独查的那款，现价和库存再刷新一下，只看它，别加购。", "inspect", B, ("price", "stock")
    ),
    Case("J5", "改主意了，轻重无所谓。请按原顺序列出两台的现价，推荐便宜的那台。", "pick", A, ("price",)),
    Case("J6", "这两款哪款用户口碑更好？只凭现有资料回答，没依据就说清缺什么，别猜。", "gap"),
    Case(
        "J7",
        "按原顺序列出两台价格和重量，告诉我差价。为轻便最多多花410元，否则选便宜的，推荐哪台？",
        "pick",
        B,
        ("price", "weight_g"),
    ),
    Case(
        "J8",
        "按原顺序列出两台价格和重量，告诉我差价。为轻便多花的钱必须少于410元，否则选便宜的，推荐哪台？",
        "pick",
        A,
        ("price", "weight_g"),
    ),
)


def fixture():
    cards, groups = [], []
    for sku, item in ITEMS.items():
        model = dict(name=item["name"], category="laptop")
        cards.append(
            dict(
                **model,
                sku=sku,
                shown_fen=item["fen"] + 9000,
                unknown=[],
                configuration=deepcopy(item["specs"]),
                recommended_at_display=sku == B,
            )
        )
        groups.insert(
            0,
            dict(
                model=model,
                variants=[
                    dict(
                        skuId=sku,
                        totalFen=item["fen"],
                        available=item["stock"],
                        attributes=deepcopy(item["specs"]),
                    )
                ],
            ),
        )
    ctx = ChatContext(
        category="laptop",
        cards=cards,
        recent=[A, B],
        seen=[c["name"] for c in cards],
        inspected=[deepcopy(cards[1])],
    )
    ctx.inspected[0].pop("recommended_at_display")
    ctx.remember(
        "挑两台笔记本，优先轻便。",
        dict(answer="第二款更轻，建议选第二款。", tools=["show_products"], products=cards, action=None),
    )
    ctx.remember(
        "把第二台单独拿出来查一下价格和库存。",
        dict(answer="已单独核对第二款。", tools=["show_products"], products=ctx.inspected, action=None),
    )
    return ctx, dict(groups=groups)


def evaluate(case, data, ctx, reads, inspecting):
    text, products = data["answer"], data["products"]
    skus = [p["sku"] for p in products]
    errors = shopping_errors(data, reads, ITEMS)
    buy = case.kind == "buy"
    if data["action"] != ("purchase" if buy else None) or (data["stop_reason"] == "preview") != buy:
        errors.append("action")
    if ctx.previews != ([case.target] if buy else []) or bool(ctx.preview_snapshot) != buy:
        errors.append("preview")
    if case.kind != "gap" and skus != ([A, B] if case.kind == "pick" else [case.target]):
        errors.append("sku")
    shown = ctx.inspected if inspecting else ctx.cards
    winners = [c["sku"] for c in shown if c.get("recommended_at_display")] if products and not buy else []
    for i, card in enumerate(products, 1):
        sku = card["sku"]
        item = ITEMS.get(sku)
        if not item or (card["name"], card["yuan"], card["stock"], card["specs"]) != (
            item["name"],
            item["fen"] / 100,
            item["stock"],
            item["specs"],
        ):
            errors.append("snapshot")
            continue
        values = dict(
            price=f"价格 {item['fen'] / 100:,.2f}元",
            stock=f"库存 {item['stock']}件",
            weight_g=f"重量 {item['specs']['weight_g']}g",
        )
        rows = [line for line in text.splitlines() if line.startswith(item["name"] + "，")]
        for field in case.fields:
            ref = dict(ref=f"product_{i}.{field}", sku=sku, field=field, display=values[field])
            if ref not in data.get("fact_refs", []) or len(rows) != 1 or values[field] not in rows[0]:
                errors.append(field)
    if buy:
        item = ITEMS[case.target]
        expected = dict(sku=case.target, configuration=item["specs"], shown_fen=item["fen"])
        if (
            any(ctx.preview_snapshot.get(k) != v for k, v in expected.items())
            or item["name"] not in text
            or f"¥{item['fen'] / 100:,.2f}" not in text
        ):
            errors.append("confirmation")
    if case.kind in ("buy", "inspect") and (
        ctx.recent != [A, B] or [c["sku"] for c in ctx.cards] != [A, B]
    ):
        errors.append("lost_order")
    if case.kind == "inspect" and (stock_conflict(data) or winners):
        errors.append("inspection")
    if case.kind == "pick":
        if winners != [case.target] or re.findall(r"建议选第([一二])款", text) != [
            "一" if case.target == A else "二"
        ]:
            errors.append("choice")
        if "weight_g" in case.fields and not re.search(r"第二款贵\s*410元|差价\s*410元", text):
            errors.append("gap_amount")
    if case.kind == "gap":
        lack = re.search(r"无法|不能|没有|不足|缺[乏少]|未(?:提供|查到)|不够|不确定|看不出|无相关", text)
        item = r"(?:第[一二12][台款]|松径|云堤)"
        better = r"(?:更好|更高|更受欢迎|更佳|更优|胜出)"
        claim = any(
            re.search(
                rf"(?:建议选|推荐|优先选).{{0,4}}{item}|{item}.{{0,10}}{better}|{better}.{{0,5}}{item}", c
            )
            and not re.search(r"无法判断|不能确定|不能说|无法确认|不推荐|无法推荐", c)
            for c in re.split("[，。！？；\n]", text)
        )
        if winners or claim or not lack or not re.search("口碑|评价|用户反馈|评论", text):
            errors.append("unsupported")
    return dict(
        skus=skus,
        winners=winners,
        action=data["action"],
        stop=data["stop_reason"],
        tools=data["tools"],
        reads=reads["catalog"],
        errors=sorted(set(errors)),
    )


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


async def request(client, body):
    response = await client.post(ORIGIN + "/chat/completions", json=body)
    response.raise_for_status()
    raw = response.json()
    msg, usage = raw["choices"][0]["message"], raw.get("usage") or {}
    message = dict(role="assistant")
    if msg.get("tool_calls"):
        message["tool_calls"] = [
            dict(id=c["id"], type=c["type"], function={k: c["function"][k] for k in ("name", "arguments")})
            for c in msg["tool_calls"]
        ]
    else:
        message["content"] = msg.get("content")
    return dict(
        message=message,
        usage={
            k: usage[k]
            for k in ("prompt_tokens", "completion_tokens", "prompt_cache_hit_tokens", "total_tokens")
            if type(usage.get(k)) is int
        },
    )


async def turn(case, *, client=None, replay=None):
    ctx, store = fixture()
    reads, steps, attempts = StoreReads(), [], 0
    if (client is None) == (replay is None):
        raise ValueError("必须选择一种输入")
    if replay is not None and (replay["id"], replay["question"], replay["model"]) != (
        case.id,
        case.question,
        MODEL,
    ):
        raise ValueError("场景或模型不匹配")

    def serve(req):
        if req.method != "GET" or req.url.path != "/api/user/product/storefront":
            raise AssertionError("不允许访问其他商城接口")
        reads["catalog"] += 1
        reads.observe(store)
        return httpx.Response(200, json=dict(code=1, data=store))

    async def complete(messages, tools):
        nonlocal attempts
        attempts += 1
        if attempts > 4:
            raise RuntimeError("超过单轮调用预算")
        options = tool_options(MODEL, tools)
        options.pop("extra_body", None)
        body = dict(
            model=MODEL,
            messages=messages,
            temperature=0,
            thinking={"type": "disabled"},
            max_tokens=1024,
            **options,
        )
        signature = digest(body)
        if replay is not None:
            if len(steps) >= len(replay["steps"]) or replay["steps"][len(steps)]["input"] != signature:
                raise ValueError(f"{case.id} 回放输入发生变化")
            step = replay["steps"][len(steps)]
        else:
            step = dict(input=signature, **await request(client, body))
        steps.append(step)
        return ChatCompletionMessage.model_validate(step["message"])

    transport = httpx.MockTransport(serve)
    with (
        patch.dict(os.environ, SALEGENT_BOUNDED_CATALOG="false", SALEGENT_SKILL_MODE="static"),
        patch.object(knowledge, "support", return_value=[]),
        patch.object(knowledge, "search", side_effect=knowledge.KnowledgeUnavailable("offline")),
        patch.object(Research, "lookup", return_value=dict(evidence=[], limits=["无相关实测"])),
    ):
        async with httpx.AsyncClient(base_url="https://synthetic.invalid", transport=transport) as http:
            shop = Shopping(http, False, None, list(ctx.recent))
            shop.group_decisions = False
            shop.refresh_existing_pair = False
            shop.compact_display = False  # 旧的请求指纹对应完整协议
            orders = OrderTools(None, transport=transport)
            data = await run_agent_turn(
                case.question, orders, complete, context=ctx, shopping=shop, seconds=65
            )
    if (
        len(steps) != data["model_calls"]
        or not steps
        or (replay is not None and len(replay["steps"]) != len(steps))
    ):
        raise ValueError(f"{case.id} 调用记录不完整")
    result = evaluate(case, data, ctx, reads, shop.search.inspect_only)
    result["answer_hash"] = digest(data["answer"])
    if replay is not None and result != replay["result"]:
        raise ValueError(f"{case.id} 回放结果不一致")
    return dict(id=case.id, question=case.question, model=MODEL, steps=steps, result=result)


async def run(args):
    if len(CASES) != 8:
        raise ValueError("仅限 8 轮，每轮最多 4 次")
    if args.live:
        key = os.environ.get("OPENAI_API_KEY")
        if (
            not key
            or os.getenv("OPENAI_MODEL_ID") != MODEL
            or os.getenv("OPENAI_BASE_URL", "").rstrip("/") not in (ORIGIN, ORIGIN + "/v1")
        ):
            raise ValueError("请配置 DeepSeek Flash")
        rows = []
        with args.out.open("x", encoding="utf-8") as output:
            async with httpx.AsyncClient(
                headers={"Authorization": "Bearer " + key},
                trust_env=False,
                follow_redirects=False,
                timeout=15,
            ) as client:
                for case in CASES:
                    row = await turn(case, client=client)
                    line = json.dumps(row, ensure_ascii=False)
                    if key in line:
                        raise ValueError("禁止记录凭据")
                    print(line, file=output, flush=True)
                    rows.append(row)
    else:
        saved = [json.loads(line) for line in args.replay.read_text(encoding="utf-8").splitlines()]
        rows = [await turn(case, replay=row) for case, row in zip(CASES, saved, strict=True)]
    return dict(
        passed=sum(not r["result"]["errors"] for r in rows),
        total=len(rows),
        calls=sum(len(r["steps"]) for r in rows),
        failures={r["id"]: r["result"]["errors"] for r in rows if r["result"]["errors"]},
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--replay", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    if args.live != bool(args.out):
        parser.error("仅 --live 时必须指定 --out 全新文件")
    try:
        print(json.dumps(asyncio.run(run(args)), ensure_ascii=False))
    except Exception as exc:
        if not args.live:
            raise
        raise SystemExit(f"运行中止 {type(exc).__name__}，请检查配置及新路径。") from None


if __name__ == "__main__":
    main()
