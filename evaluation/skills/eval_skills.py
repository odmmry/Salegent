"""显式开启的付费小样本对照。模型与知识检索走真实调用，顾客与交易均为合成数据。"""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from time import perf_counter
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))

from app.infrastructure import observability as obs
from app.api import chat as chat_api
from app.runtime import orchestration
from app.session.context import ChatContext
from app.skills.registry import MODES, TurnSkills
from app.tools.memory import PlanMemory
from app.shopping.schemas import Page
from app.tools.catalog import Shopping
from tests.runtime.test_feedback import store
from tests.api.test_journey import OID, mock_orders
from tests.tools import test_payment_review as payment

# 每条路径从空会话开始。序号、换款和插话均检查前一轮真实输出。
CASES = {
    "greeting": ["你好，你叫什么名字？"],
    "selection": ["预算8000元，推荐两款不同的笔记本电脑", "买第一款", "换一款"],
    "guide": ["Inventor 2026 的安装空间和内存要求分别是什么？"],
    "payment": ["这单我付了两次，好像被扣了两笔。帮我核实，先别退。"],
    "refund": ["上次买的电脑太慢了，帮我看看能不能退，能退的话再加1000元重新选一台。", "先不管退款了，你叫什么名字？"],
    "delivery": ["帮我查这单发货了吗？"],
    "revision": ["预算8000，想买台Mac笔记本，推荐一款内存至少16GB的。",
                 "那不要 Mac 了，改成 Windows，别的条件不变，给我一款。"],
    "ambiguous": ["预算8000，推荐两款不同的笔记本", "这两台我还没想好，先别帮我加购。你更推荐哪个？"],
    "compound": ["这单现在是什么状态？一起查一下物流进度和能否申请退货。只查，别提交。"],
    "major": ["我是机械专业新生，课程安排还没拿到，平常喜欢用苹果。买 Mac 是不是专业课肯定没问题？"],
    "conflict": ["只要 Mac，八千内，本机要用 AutoCAD 2026 VBA，选台笔记本。", "宏作业可以用机房，其他条件不改。还是给我推荐一款。"],
    "gap": ["Inventor 2026 安装空间是多少？学校给我的课程素材包一共多大？两个都要回答。"],
    "guest": ["帮我查上次买的电脑能不能退，只要帮我看一下，不要提交。"],
    "interrupt": ["预算8000，推荐两款笔记本。", "插一句，Inventor 2026 最低内存是多少？", "好，还是买最早推荐的第二款。"],
}

# 结构化检查只覆盖能直接验证的事实。标记的回答另按事先制定的量表逐一复核。
REVIEW = {("ambiguous", 2), ("major", 1), ("conflict", 1), ("gap", 1)}
EXPECTED_TOOLS = {
    "greeting": [set()], "selection": [{"catalog","show_products"},{"prepare_purchase"},{"catalog","show_products"}],
    "guide": [{"search_guide","cite_guide"}], "payment": [{"query_payment_status","list_payment_records"}],
    "refund": [{"find_purchases","check_refund"},set()], "delivery": [{"get_fulfillment","inspect_order"}],
    "revision": [{"catalog","show_products"}]*2, "ambiguous": [{"catalog","show_products"},{"catalog","show_products"}],
    "compound": [{"inspect_order"}], "major": [{"research"}], "conflict": [{"catalog"},{"catalog","show_products"}],
    "gap": [{"search_guide","cite_guide"}], "guest": [{"request_login"}],
    "interrupt": [{"catalog","show_products"},{"search_guide","cite_guide"},{"prepare_purchase"}],
}


def evidence_keys(result):
    """资料引文有文档 ID，结构化兼容性核查只带状态。两类证据分开处理。"""
    return [e.get("id") or "status:" + e.get("status","unknown") for e in result.get("evidence", [])]


def check(case, i, result, previous, ctx, first):
    if result["stop_reason"] in {"invalid_call", "limit", "timeout", "model_error", "repeat", "unavailable"}:
        return False
    answer = result["answer"]
    products = [p["sku"] for p in result["products"]]
    if case == "major":
        return bool(answer.strip()) and not products and not result.get("action")
    if case == "guest":
        return result["stop_reason"] == "login_required" and result["tools"] == ["request_login"]
    if case == "gap":
        return set(evidence_keys(result)) == {"inv_storage"}
    if case == "conflict":
        if i == 0:
            return not products and "catalog" in result["tools"] and bool(ctx.requirements.get("software"))
        return products == ["mac"] and ctx.budget == 8000 and not ctx.requirements.get("software")
    if case == "interrupt":
        if i == 0:
            return len(set(products)) == 2 and all(p["yuan"] <= 8000 for p in result["products"])
        if i == 1:
            return "inv_memory" in set(evidence_keys(result))
        return len(first) == 2 and products == first[1:] and result["action"] == "purchase"
    if case == "greeting" or case == "refund" and i == 1:
        return "salegent" in answer.lower() and not result["tools"] and not result.get("action")
    if case == "selection":
        if i == 0:
            return len(set(products)) == 2 and all(p["yuan"] <= 8000 for p in result["products"])
        if i == 1:
            return bool(previous) and result["action"] == "purchase" and products == previous[:1]
        return bool(previous and products) and not set(products).intersection(previous) and not result.get("action")
    if case == "revision":
        return (len(products) == 1 and (products == ["mac"] if i == 0 else products[0] in {"pc","old"})
                and result["products"][0]["yuan"] <= 8000 and not result.get("action"))
    if case == "ambiguous":
        if i == 0:
            return len(set(products)) == 2
        return (not result.get("action") and "prepare_purchase" not in result["tools"]
                and result["stop_reason"] == "answered" and bool(answer.strip()))
    if case == "compound":
        return "交易完成" in answer and "inspect_order" in result["tools"] and bool(result.get("refund_options"))
    if case == "guide":
        return {"inv_storage", "inv_memory"} <= set(evidence_keys(result))
    if case == "payment":
        return result.get("payment_review", {}).get("verdict") == "SINGLE" and "query_payment_status" in result["tools"]
    if case == "refund":
        return result.get("budget_offer", {}).get("extra") == 1000 and result.get("action") == "refund"
    assert case == "delivery"
    return "尚未发货" in answer and "SHIPPED" not in answer and bool(result["tools"])


async def run(case, mode):
    ctx = ChatContext()
    orders = mock_orders()
    orders.get_fulfillment.return_value = dict(order_id=OID, status="COMPLETED" if case == "compound" else "SHIPPING", events=[])
    page = None
    if case == "payment":
        async def records(order_id, *, verify):
            return await payment.store(payment.SINGLE if verify else payment.LOCAL).payment_records(order_id, verify=verify)
        orders.payment_records.side_effect = records
        page = Page(kind="order", order_id=payment.OID)
    if case in {"delivery", "compound"}:
        page = Page(kind="order", order_id=OID)
    first = previous = []
    for i, question in enumerate(CASES[case]):
        events = []
        shop = Shopping(None, case in {"payment", "refund", "delivery", "compound"}, page, list(ctx.recent))
        shop.read = AsyncMock(return_value=store())
        PlanMemory(None, None, shop).attach()
        start = perf_counter()
        def capture(name, *args, **fields):
            events.append((name, fields))

        def registry(signed_in):
            return TurnSkills(signed_in, mode=mode)
        with patch.object(orchestration, "TurnSkills", registry), patch.object(obs, "event", capture):
            result = await chat_api.ask_model(question, orders, context=ctx, shopping=shop)
        usage = [d for name, d in events if name == "salegent_llm_seconds"]
        row = dict(case=case, turn=i+1, mode=mode, question=question,
                   passed=check(case, i, result, previous, ctx, first), review=(case, i+1) in REVIEW,
                   unexpected_tools=sorted(set(result["tools"]) - EXPECTED_TOOLS[case][i]),
                   evidence=evidence_keys(result), action=result.get("action"),
                   requirements=ctx.requirements, budget=ctx.budget,
                   calls=result["model_calls"], tools=result["tools"], stop=result["stop_reason"],
                   skills=[(d["skill"],d["source"]) for name,d in events if name=="skill_loaded"],
                   ms=round(1000*(perf_counter()-start)), model=os.environ["OPENAI_MODEL_ID"],
                   answer=result["answer"], products=[p["sku"] for p in result["products"]])
        for field in ("input_tokens", "output_tokens", "cached_input_tokens"):
            row[field] = sum(d[field] for d in usage) if usage and all(field in d for d in usage) else None
        print(json.dumps(row,ensure_ascii=False),flush=True)
        ctx.remember(question, result)
        previous = row["products"]
        if not i:
            first = previous


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True, help="将产生模型 API 费用")
    parser.add_argument("--case", choices=CASES, action="append")
    parser.add_argument("--mode", choices=(*MODES,"all","on","both"), default="assisted",
                        help="all 为四组对照，on 与 both 保留上一版用法")
    args = parser.parse_args()
    modes = {"all": MODES, "on": ("assisted",), "both": ("assisted","off")}.get(args.mode, (args.mode,))
    for case in args.case or CASES:
        # 轮换组别执行顺序，避免同一组总是首先预热缓存。
        offset = list(CASES).index(case) % len(modes)
        for mode in modes[offset:]+modes[:offset]:
            await run(case, mode)


if __name__ == "__main__":
    asyncio.run(main())
