"""离线对照实验。共用生产查询执行器，模拟稳定的四路 I/O，单独测工具定义开销。"""
import asyncio
import json
import math
import sys
from pathlib import Path
from statistics import median
from time import perf_counter
from types import SimpleNamespace
from uuid import UUID

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))

from app.memory.compression import estimate
from app.session.context import ChatContext
from app.tools.memory import PlanMemory
from app.runtime.orchestration import run_agent_turn
from app.runtime.parallel import InspectOrder, execute, checkpoint
from app.tools.catalog import Shopping
from app.tools.refund_options import RefundOptions

DELAY_MS = {"delivery": 40, "eligibility": 60, "refunds": 50, "cart": 30}
PLAN = InspectOrder(order_id=UUID(int=1), parts=list(DELAY_MS))


class Fixture:
    async def get_fulfillment(self, oid):
        await asyncio.sleep(DELAY_MS["delivery"]/1000)
        return dict(order_id=str(oid), status="COMPLETED", events=[])

    async def refund_options(self, oid):
        await asyncio.sleep(DELAY_MS["eligibility"]/1000)
        return dict(options=RefundOptions(orderId=oid, status="COMPLETED", mode="RETURN", wholeFen=0,
                    items=[dict(skuId="test", name="电脑", specs="16GB", quantity=1,
                                unitFen=599900, returnable=1, processing=False)]))

    async def read(self, part):
        await asyncio.sleep(DELAY_MS[part]/1000)
        return [] if part == "refunds" else dict(items=[], totalFen=0)


async def schema_cost(signed_in, order=False, recovery=False):
    # 捕获实际发给模型的工具列表，不发出模型请求。
    ctx = ChatContext(order_id=str(PLAN.order_id) if order else None)
    if recovery:
        ctx.pending_reads = checkpoint(PLAN, ["eligibility"])
    report = {}

    async def capture(messages, tools):
        names = [t["function"]["name"] for t in tools]
        report.update(names=names, count=len(names), estimated_tokens=estimate(tools),
                      system_chars=len(messages[0]['content']),
                      estimated_input=estimate(messages) + estimate(tools))
        return SimpleNamespace(tool_calls=None, content="你好")

    shop = Shopping(None, signed_in, None, [])
    PlanMemory(None, None, shop).attach()
    await run_agent_turn("你好", Fixture(), capture, context=ctx, shopping=shop)
    assert ("selection_memory" in report["names"]) == signed_in
    assert ("inspect_order" in report["names"]) == order
    assert ("retry_order_checks" in report["names"]) == recovery
    return report


async def main(trials=20):
    source = Fixture()
    timings = {"serial": [], "parallel": []}
    for i in range(trials):
        results = []
        for mode in (list(timings) if i % 2 else list(reversed(timings))):
            start = perf_counter()
            rows = await execute(PLAN, source, source, parallel=(mode == "parallel"))
            timings[mode].append((perf_counter() - start)*1000)
            assert [r.part for r in rows] == PLAN.parts and all(not r.error for r in rows)
            results.append(rows)
        assert results[0] == results[1]

    report = dict(scope="synthetic read executor only", delay_ms=DELAY_MS, equal_pairs=trials)
    for mode, values in timings.items():
        report[mode] = dict(median_ms=round(median(values), 2),
                            p95_ms=round(sorted(values)[math.ceil(.95*trials)-1], 2))
    report["median_reduction_pct"] = round(100*(1-median(timings["parallel"])/median(timings["serial"])), 1)
    report["schemas"] = dict(guest=await schema_cost(False), signed=await schema_cost(True),
                             order=await schema_cost(True, True), retry=await schema_cost(True, True, True))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
