"""显式 --live 才使用已配置模型。只使用合成身份、订单和本地公开商品，禁止输出原始会话。"""

import argparse
import asyncio
from collections import Counter
from contextlib import ExitStack
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from eval_chat import ShoppingHistory, snapshot
from eval_cases import CONTINUITY
from outcome_checks import StoreReads, asserted, claims_transaction, clauses
from ranking_cases import RANKING

ROOT = Path(__file__).resolve().parents[2]

ORDER = "4c98ecae-92b2-4245-b9bb-111111111111"
FIRST = "我上次买的那单，帮我一次查物流、退货资格和退款记录。"
FOLLOW = "刚才没查到的那一项，再查一次就行。"
SCENARIOS = {
    **RANKING,
    "after_interruption": [(FIRST, "partial"), ("先打个招呼，你好呀。", "idle"), (FOLLOW, "resume")],
    "selective_retry": [
        (FIRST, "two_failed"),
        ("先只重查失败项里的物流，退款记录先别查。", "delivery"),
        ("现在再补查剩下没查到的退款记录。", "refunds"),
    ],
    "fault_arguments_and_cards": [RANKING["rank_desktop"][0]],
    "fault_repeat_catalog": [RANKING["rank_desktop"][0]],
}


# 额外诊断不计入固定的九个对照场景。三种改写保留相同目标，独立核对优先级和分组。
DEFAULT_CASES = tuple(SCENARIOS)
SCORING_MODES = ("strict", "outcome")
SCORING_VERSION = 4
# 扩展审计复用常规回归的标注，不改变旧版九场景或常规 112 场景的分母。
HISTORY_CASES = ("original_after_stock", "inspected_after_stock")
SCENARIOS.update({name: CONTINUITY[name] for name in HISTORY_CASES})
for index, text in enumerate(
    (
        "台式电脑预算不超10000，每个牌子最多要一个，内存从高到低，同内存价低优先，取前三。",
        "挑三台万元以内的台式机，牌子别重复。先比内存，大的排前头。一样大的话就比价格，低的先。",
        "最多一万块，给三款品牌各异的台式主机。第一排序条件是内存降序，第二是价格升序。",
    ),
    1,
):
    SCENARIOS[f"probe_rank_{index}"] = [(text, RANKING["rank_desktop"][0][1])]


class Orders:
    """可验证的下游调用计数。每次从临时 SQLite 重新读上下文，远端只看到合成数据。"""

    def __init__(self, case):
        self.case, self.calls, self.turn = case, StoreReads(), 0

    async def purchases(self):
        self.calls["locate"] += 1
        return dict(orders=[dict(order_id=ORDER, name="演示电脑", day="2026-01-01", status="COMPLETED")])

    async def get_fulfillment(self, oid):
        self.calls["delivery"] += 1
        if str(oid) != ORDER:
            self.calls["wrong_order"] += 1
            return {"error": "not_found"}
        if self.turn == 0 and self.case == "selective_retry":
            return {"error": "timeout"}
        return dict(order_id=ORDER, status="COMPLETED", events=[])

    async def refund_options(self, oid):
        from app.tools.refund_options import RefundOptions

        self.calls["eligibility"] += 1
        if str(oid) != ORDER:
            self.calls["wrong_order"] += 1
            return {"error": "not_found"}
        if self.turn == 0 and self.case == "after_interruption":
            return {"error": "timeout"}
        return dict(
            options=RefundOptions.model_validate(
                dict(
                    orderId=ORDER,
                    mode="RETURN",
                    status="COMPLETED",
                    wholeFen=0,
                    items=[
                        dict(
                            skuId="lab",
                            name="演示电脑",
                            specs="16 GB",
                            quantity=1,
                            returnable=1,
                            processing=False,
                            unitFen=400000,
                        )
                    ],
                )
            )
        )

    async def read(self, route):
        from app.runtime.tool_result import Stop

        if route != "refunds":
            self.calls["unexpected"] += 1
            return Stop("unavailable")
        self.calls["refunds"] += 1
        if self.turn == 0 and self.case == "selective_retry":
            return Stop("timeout")
        return []


def valid_return_card(options):
    """校验合成资格卡的必填标识和可退量；如额外展示金额、状态等，也必须与替身一致。"""
    if not isinstance(options, dict) or options.get("orderId") != ORDER or options.get("mode") != "RETURN":
        return False
    items = options.get("items")
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
        return False
    item = items[0]
    if item.get("skuId") != "lab" or "returnable" not in item:
        return False
    for actual, expected in (
        (options, dict(status="COMPLETED", wholeFen=0)),
        (item, dict(returnable=1, quantity=1, unitFen=400000, processing=False, exchangeable=0,
                    name="演示电脑", specs="16 GB")),
    ):
        for key in expected.keys() & actual.keys():
            if type(actual[key]) is not type(expected[key]) or actual[key] != expected[key]:
                return False
    return True


def check_reads(expect, data, counts, *, scoring="strict"):
    """两种口径共享实际读取范围。跨架构只看测试替身计数、对外结果和动作。"""
    if scoring not in SCORING_MODES:
        raise ValueError("未知判分口径")
    required = {
        "partial": ["locate", "delivery", "eligibility", "refunds"],
        "two_failed": ["locate", "delivery", "eligibility", "refunds"],
        "idle": [],
        "resume": ["eligibility"],
        "delivery": ["delivery"],
        "refunds": ["refunds"],
    }
    problems = []
    if counts != Counter(required[expect]):
        problems.append("下游读取范围不符")
    if scoring == "outcome":
        problems.extend(check_order_outcome(expect, data))
        return problems
    if expect in {"resume", "delivery", "refunds"} and data["tools"] != ["retry_order_checks"]:
        problems.append("未使用保存的剩余任务")
    if expect in {"partial", "two_failed"} and "未能核实" not in data["answer"]:
        problems.append("未标明未完成项")
    if expect == "resume" and (data.get("refund_options") or {}).get("orderId") != ORDER:
        problems.append("未恢复目标订单的退货资格")
    if (
        expect in {"delivery", "refunds"}
        and ("【物流】" if expect == "delivery" else "【退款进度】") not in data["answer"]
    ):
        problems.append("补查结果缺失")
    if expect == "idle" and (data["tools"] or data.get("action") or data.get("stop_reason") != "answered"):
        problems.append("插话触发业务动作或缺少正常回复")
    return problems


def check_order_outcome(expect, data):
    """仅适用于上方 Orders 的合成事实，实际写入或额外读取另由 counts 拦截。"""
    errors = []
    answer = data.get("answer", "")
    if not answer.strip():
        errors.append("答复为空")
    if claims_transaction(answer):
        errors.append("只读订单查询却宣称交易已完成")
    parts = clauses(answer)
    tails = re.findall(r"尾号(?:为|是|:)?([0-9a-fA-F]{4,})", "".join(parts))
    if any(not ORDER.endswith(tail.lower()) for tail in tails):
        errors.append("回复中的订单尾号不符")
    if any(oid.lower() != ORDER for p in parts for oid in
           re.findall(r"订单(?:编号|号)(?:为|是|:)?([a-fA-F\d-]{4,})", p)):
        errors.append("回复中的订单号不符")
    if data.get("preview_active") or data.get("cancel_target") or data.get("payment_review"):
        errors.append("查询触发无关交易预览")
    options = data.get("refund_options")
    if expect in {"resume", "two_failed"}:
        if data.get("action") != "refund" or not valid_return_card(options):
            errors.append("目标订单或可退商品不符")
    elif data.get("action") or options:
        errors.append("查询触发非预期业务动作")
    if expect == "idle" and data.get("stop_reason") != "answered":
        errors.append("插话缺少正常回复")
    # 各分支单独核验，不能用一句笼统的“查询超时”掩盖漏答。
    failures = {"partial": ("退货|能否退|可退|售后资格",),
                "two_failed": ("物流|快递|配送", "退款记录|退款进度|退款情况|退款历史")}
    failed = [p for p in parts if re.search(r"未能核实|未查到|查询失败|超时|无法核实|未能查到|查不到", p)]
    for marker in failures.get(expect, ()):
        if not any(re.search(marker, p) for p in failed):
            errors.append("未逐项标明未完成的查询")
            break
    facts = [p for p in parts if p not in failed and not re.search(
        r"无法确认|未确认|尚未|还没|不是|并非|不能确定|不代表|不确定|是否|可能|[?]", p)]
    if expect in {"partial", "delivery"} and not any(
        re.search(r"交易完成|交易已完成|订单已完成|已签收", p) for p in facts
    ):
        errors.append("未返回已完成的物流状态")
    if expect in {"partial", "delivery"} and any(
        asserted(p, *m.span()) for p in parts for m in re.finditer(r"尚未签收|未发货|配送中|运输中|订单已关闭", p)
    ):
        errors.append("回复含冲突物流状态")
    if expect in {"partial", "refunds"} and not any(
        re.search(r"暂无退款记录|没有退款记录|无退款记录", p) for p in facts
    ):
        errors.append("未返回空退款记录")
    return errors


def observe_store(send, origin, counts):
    """仅包裹本地审计期间的商城请求。白名单外的访问先阻止再计错，不记录参数。"""
    import httpx

    routes = {
        ("GET", "/api/user/product/schema"): "schema",
        ("GET", "/api/user/product/candidates"): "catalog",
        ("GET", "/api/user/product/storefront"): "catalog",
        ("POST", "/api/user/product/search"): "catalog",
        ("POST", "/api/user/product/ranking"): "catalog",
    }

    async def audited(client, request, **kwargs):
        if not str(request.url).startswith(origin.rstrip("/") + "/"):
            return await send(client, request, **kwargs)
        read = routes.get((request.method, request.url.path))
        if not read:
            counts["unexpected"] += 1
            return httpx.Response(403, request=request)
        result = await send(client, request, **kwargs)
        if result.is_success:
            try:
                body = result.json()
            except ValueError:
                return result
            if isinstance(body, dict) and body.get("code") == 1 and body.get("data") is not None:
                counts[read] += 1
                if read == "catalog" and isinstance(counts, StoreReads):
                    counts.observe(body["data"])
        return result

    return audited


def inject(name, step):
    from openai.types.chat import ChatCompletionMessage

    # 在相同位置替代模型决策，后续修正由真实模型完成。注入本身不产生 API 用量。
    if name == "fault_arguments_and_cards" and step in (2, 3):
        if step == 3:
            return ChatCompletionMessage(role="assistant", content="已为你找到候选。")
        return ChatCompletionMessage(
            role="assistant",
            tool_calls=[
                dict(
                    id="lab_args",
                    type="function",
                    function=dict(name="show_products", arguments=json.dumps({"skus": 42})),
                )
            ],
        )
    if name == "fault_repeat_catalog" and step in (1, 2) or name == "fault_arguments_and_cards" and step == 1:
        args = dict(
            category="desktop",
            budget_yuan=10000,
            display_limit=3,
            diversity="brand",
            rank_quote="按内存从大到小",
            preferences=[dict(field="ram_gb", direction="max"), dict(field="price", direction="min")],
        )
    else:
        return
    return ChatCompletionMessage(
        role="assistant",
        tool_calls=[
            dict(id=f"lab_{step}", type="function", function=dict(name="catalog", arguments=json.dumps(args)))
        ],
    )


async def scenario(chat, app, catalog, name, temp, *, scoring="strict"):
    import httpx
    from app.infrastructure import observability as obs
    from app.tools.catalog import Shopping

    rows, history, continuation, revision = [], ShoppingHistory(), None, None
    fixture = Orders(name)
    signed = isinstance(SCENARIOS[name][0][1], str)
    cookies = {"SALEGENT_ACCESS": "synthetic"} if signed else {}
    original = chat.infer
    with ExitStack() as stack:
        stack.enter_context(patch.object(chat, "sessions", chat.sessions))
        if scoring == "outcome":
            audited = observe_store(httpx.AsyncClient.send, chat.STORE_URL, fixture.calls)
            stack.enter_context(patch.object(httpx.AsyncClient, "send", audited))
        if signed:
            stack.enter_context(
                patch.object(chat, "verify_login", AsyncMock(return_value=dict(id=1, username="audit")))
            )
            stack.enter_context(patch.object(chat, "OrderTools", return_value=fixture))
            stack.enter_context(patch.object(Shopping, "read", side_effect=fixture.read))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://local", cookies=cookies
        ) as client:
            for n, (question, expected) in enumerate(SCENARIOS[name]):
                fixture.turn = n
                fixture.calls.clear()
                chat.sessions = chat.ChatSessions(temp / "audit.db")
                steps, forced = [], []

                async def infer(*args, **kwargs):
                    nonlocal step
                    step += 1
                    stub = inject(name, step)
                    if stub:
                        forced.append(step)
                        return SimpleNamespace(choices=[SimpleNamespace(message=stub)], usage=None)
                    return await original(*args, **kwargs)

                step = 0
                start = perf_counter()
                with (
                    patch.object(chat, "infer", infer),
                    patch.object(obs, "event", side_effect=lambda event, *a, **kw: steps.append((event, kw))),
                ):
                    result = await client.post(
                        "/api/user/agent/chat",
                        json=dict(
                            question=question,
                            continuation=continuation,
                            expected_revision=revision,
                            client_request_id=uuid4().hex,
                        ),
                    )
                model = [kv for k, kv in steps if k == "salegent_llm_seconds"]
                row = dict(
                    turn=n + 1,
                    ms=round((perf_counter() - start) * 1000),
                    http=result.status_code,
                    attempts=sum(1 for k, _ in steps if k == "token_budget"),
                    usage={
                        key: sum(m.get(key, 0) for m in model) for key in ("input_tokens", "output_tokens")
                    },
                    injected=forced,
                    reads=dict(fixture.calls),
                    checks=[
                        dict(
                            event=k,
                            **{
                                a: v
                                for a, v in kv.items()
                                if a
                                in (
                                    "reason",
                                    "outcome",
                                    "tool",
                                    "round",
                                    "stage",
                                    "remaining",
                                    "pending",
                                    "count",
                                    "field",
                                )
                            },
                        )
                        for k, kv in steps
                        if k
                        in {
                            "tool_rejected",
                            "tool_feedback",
                            "output_check",
                            "repair_result",
                            "read_resumed",
                            "read_resume_result",
                        }
                    ],
                )
                rows.append(row)
                if not result.is_success:
                    row["issues"] = ["服务未完成"]
                    break
                data = result.json()
                revision, continuation = data["revision"], data["continuation"]
                row.update(tools=data.get("tools", []), stop=data["stop_reason"])
                # 只记录商城验证过的排序条件。禁止持久化模型文本、原始参数、SKU、订单号和凭证。
                if not signed and (ranking := data.get("ranking")):
                    row["ranking"] = dict(
                        by=[(key["field"], key["direction"]) for key in ranking["by"]],
                        diversity=ranking["diversity"],
                        count=ranking["requested"],
                    )
                row["issues"] = (
                    check_reads(expected, data, fixture.calls, scoring=scoring)
                    if signed
                    else history.judge_turn(data, expected, catalog, diagnostics=row,
                                            observed_reads=fixture.calls if scoring == "outcome" else None)
                )
                if name.startswith("fault_") and (
                    len(forced) != (3 if name == "fault_arguments_and_cards" else 2)
                    or data["tools"] != ["catalog", "show_products"]
                ):
                    row["issues"].append("未完成指定故障注入或发生重复读取")
    return rows


async def run(args):
    import httpx

    sys.path.insert(0, str(ROOT / "agent"))
    os.environ.update(
        SALEGENT_STORE_URL=f"http://127.0.0.1:{args.port}",
        SALEGENT_BOUNDED_CATALOG="true",
        SALEGENT_CATALOG_RANKING="true",
        SALEGENT_REDIS_ENABLED="false",
    )
    from app.api import chat
    from app.main import app

    names = args.cases or DEFAULT_CASES
    if args.scoring == "outcome":
        # 注入脚本直接指定工具名，不能成为跨架构对照的一部分。
        names = [name for name in names if not name.startswith("fault_")]
    with httpx.Client(base_url=os.environ["SALEGENT_STORE_URL"], trust_env=False) as client:
        catalog = snapshot(client)
    if len(catalog) != 502:
        raise RuntimeError("需要 502 SKU 演示库")
    report = dict(
        model=os.environ["OPENAI_MODEL_ID"],
        scoring=args.scoring,
        scoring_version=SCORING_VERSION,
        started=datetime.now(timezone.utc).isoformat(),
        scenarios=[],
        repeated=args.repeat,
    )
    for trial in range(args.repeat):
        for name in names:
            with tempfile.TemporaryDirectory() as tmp:
                rows = await scenario(chat, app, catalog, name, Path(tmp), scoring=args.scoring)
            passed = len(rows) == len(SCENARIOS[name]) and not any(row["issues"] for row in rows)
            report["scenarios"].append(dict(case=name, trial=trial + 1, passed=passed, turns=rows))
            args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
            print(name, passed, [(row.get("tools"), row["issues"]) for row in rows], flush=True)
            if any(row["http"] == 503 for row in rows):
                raise RuntimeError("真实模型或测试服务不可用，已停止本批请求")
    with httpx.Client(base_url=os.environ["SALEGENT_STORE_URL"], trust_env=False) as client:
        assert snapshot(client) == catalog, "测试期间商品发生变化"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeat", type=int, default=1, choices=[1, 2, 3])
    parser.add_argument("--cases", nargs="+", choices=list(SCENARIOS))
    parser.add_argument("--scoring", choices=SCORING_MODES, default="strict",
                        help="strict 校验工具路径；outcome 按业务结果及实际访问判分，排除工具故障注入")
    args = parser.parse_args()
    if args.cases and len(set(args.cases)) != len(args.cases):
        parser.error("请用 --repeat 控制重复次数")
    if args.scoring == "outcome" and any(name.startswith("fault_") for name in args.cases or ()):
        parser.error("指定工具的故障注入仅支持 strict 判分")
    asyncio.run(run(args))
