"""从空上下文运行。默认只重建请求并按归档响应执行，全程不读取参考答案。"""

import argparse
import asyncio
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

import httpx
from openai.types.chat import ChatCompletionMessage

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from evaluation.efficiency.cost import api, b, query, MODEL, batch, usage
from evaluation.autonomy.market import Market
from app.runtime.orchestration import run_agent_turn
from app.session.context import ChatContext
from app.shopping import group_choice, confirmation
from evaluation.autonomy import pilot
from evaluation.autonomy.market import HELD
from app.tools.catalog import Shopping
from app.tools.orders import OrderTools

ARCHIVE = b.ROOT / "docs/experiments/autonomy"
SIZES = {"dev": 8, "holdout": 24, "contrast": 24, "wide": 24, "novel": 16}
ARMS = ("base", "agent")


def tasks(split, arms=ARMS):
    inputs = b.read(HERE / (split + ".jsonl"))
    if len(inputs) != SIZES[split] or len({c["id"] for c in inputs}) != len(inputs):
        raise ValueError("对话数不匹配")
    for i, c in enumerate(inputs):
        if len(c["turns"]) != 5:
            raise ValueError("每段五轮")
        for arm in arms[:: 1 if i % 2 else -1]:
            yield dict(
                id=c["id"] + "-" + arm,
                arm=arm,
                seed=c.get("seed", c["id"]),
                held=split == "holdout" or c["cat"] in HELD,
                **({"products": c["products"]} if "products" in c else {}),
                script=[dict(q=t["q"], changes=t.get("changes", {})) for t in c["turns"]],
            )


def first_call(message):
    calls = message.get("tool_calls") or []
    if not calls:
        return "text", {}
    if len(calls) != 1:
        return "multiple", {}
    call = calls[0]["function"]
    try:
        args = json.loads(call["arguments"])
    except ValueError:
        args = {}
    return call["name"], args if isinstance(args, dict) else {}


async def one(job, saved, session, *, next_user=None, plans=False, categories=None, reuse=None):
    market = Market(job["seed"], job["held"], job.get("products"), categories=categories)
    signature = api.digest([job, market.items, market.meta, MODEL])
    if saved and (saved["protocol"] != signature or len(saved["turns"]) != len(job["script"])):
        raise ValueError("场景已变化 " + job["id"])
    ctx = ChatContext()
    turns = []
    transport = httpx.MockTransport(market.serve)
    async with httpx.AsyncClient(base_url="https://synthetic.invalid", transport=transport) as http:
        for index, current in enumerate(job["script"]):
            if next_user is not None:
                current = next_user(turns)
            market.start(index, current["changes"])
            old = saved["turns"][index] if saved else None
            steps = []
            shop = Shopping(http, False, None, list(ctx.recent))
            shop.group_decisions = job["arm"] != "base"
            shop.shopping_plans = plans  # 五轮历史实验默认保留原工具集。

            async def complete(messages, tools):
                options = api.tool_options(MODEL, tools)
                options.pop("extra_body", None)
                body = dict(
                    model=MODEL,
                    messages=messages,
                    temperature=0,
                    thinking={"type": "disabled"},
                    max_tokens=780,
                    **options,
                )
                head = dict(
                    input=api.digest(body),
                    available=[x["function"]["name"] for x in tools],
                    policy=options.get("tool_choice", "auto"),
                    pool=list(shop.candidates),
                    ranked=bool(shop.ranking),
                    inspect=bool(shop.search.inspect_only),
                )
                if old:
                    rec = old["steps"][len(steps)]
                    if any(rec[k] != v for k, v in head.items()):
                        raise ValueError(f"模型请求变化 {job['id']} #{index + 1}.{len(steps) + 1}")
                else:
                    # 修复后逐条比对实际请求。相同的历史请求沿用原响应；仅对新请求采集。
                    prior = reuse["turns"][index]["steps"] if reuse else []
                    hit = prior[len(steps)] if len(steps) < len(prior) else None
                    if hit and all(hit[k] == v for k, v in head.items()):
                        rec = hit
                    else:
                        if session is None:
                            raise ValueError(f"缺少响应 {job['id']} #{index + 1}.{len(steps) + 1}")
                        rec = dict(**head, **await query(session, body))
                steps.append(rec)
                return ChatCompletionMessage.model_validate(rec["message"])

            result = await run_agent_turn(
                current["q"],
                OrderTools(None, transport=transport),
                complete,
                context=ctx,
                shopping=shop,
                seconds=150,
            )
            if result["model_calls"] != len(steps) or not steps:
                raise ValueError("调用轨迹缺失")
            row = dict(
                steps=steps,
                reads=market.reads,
                tools=result["tools"],
                stop=result["stop_reason"],
                action=result["action"],
                answer=result["answer"],
                cards=result["products"],
                recent=list(ctx.recent),
                preview=list(ctx.previews),
                refs=result.get("fact_refs", []),
                needs=shop.needs(),
            )
            if next_user is not None:
                row["user"] = current
            # 防止随后轮次对上下文的修改污染归档。
            row = json.loads(b.dump(row))
            if old and old != row:
                raise ValueError(f"执行结果变化 {job['id']} #{index + 1}")
            turns.append(row)
            ctx.remember(current["q"], result)
    return dict(id=job["id"], protocol=signature, turns=turns)


async def run(split, path, arms=ARMS, live=False):
    jobs = list(tasks(split, arms))
    if live and ARCHIVE.resolve() in path.resolve().parents:
        raise ValueError("请另存，不能覆盖归档")
    with ExitStack() as stack:
        if "current" in arms or split == "wide" and "agent" in arms:
            stack.enter_context(patch.object(group_choice, "install", pilot.intermediate))
        if split in ("dev", "holdout", "contrast") and "agent" in arms:
            stack.enter_context(patch.object(group_choice, "install", pilot.install))
            stack.enter_context(patch.object(group_choice, "remember", return_value=None))
        offline_store(stack)
        return await batch(jobs, path, one, live, parallelism=7)


def offline_store(stack, *, original=True):
    if original:
        # 这些记录在预览否决与原始 JSON 回显检查调整前采集。
        for check in ("preview_only", "copied_context"):
            stack.enter_context(patch.object(confirmation, check, return_value=False))
    for context in (
        patch.dict(
            os.environ,
            SALEGENT_BOUNDED_CATALOG="true",
            SALEGENT_CATALOG_RANKING="false",
            SALEGENT_SKILL_MODE="static",
            SALEGENT_COMPACT_DISPLAY="true",
        ),
        patch.object(api.knowledge, "support", return_value=[]),
        patch.object(api.knowledge, "search", side_effect=api.knowledge.KnowledgeUnavailable("offline")),
        patch.object(api.Research, "lookup", return_value=dict(evidence=[], limits=["无相关实测"])),
    ):
        stack.enter_context(context)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("split", choices=SIZES)
    p.add_argument("--live", action="store_true")
    p.add_argument("--out", type=Path)
    p.add_argument("--arm", choices=(*ARMS, "current", "release"))
    args = p.parse_args()
    if (args.live or args.arm) and not args.out:
        p.error("采集或单组重放需指定独立文件")
    rows = asyncio.run(
        run(
            args.split,
            args.out or ARCHIVE / (args.split + ".jsonl"),
            (args.arm,) if args.arm else ARMS,
            args.live,
        )
    )
    print(len(rows), usage([s for r in rows for t in r["turns"] for s in t["steps"]]))
