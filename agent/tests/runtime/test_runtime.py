"""用独立的模拟库存工具验证复用和并发请求隔离，不访问商城或外部模型。"""
import asyncio
import json

import pytest
from openai.types.chat import ChatCompletionMessage

from app.runtime.loop import Arguments, Stop, Tool, run_readonly


class StockArgs(Arguments):
    sku: str


@pytest.mark.anyio
async def test_independent_readonly_runs():
    barrier = asyncio.Barrier(2)

    async def lookup(args: StockArgs):
        await asyncio.wait_for(barrier.wait(), timeout=2)
        return {"sku": args.sku}

    async def complete(messages, schemas):
        assert [s["function"]["name"] for s in schemas] == ["stock"]
        sku = messages[1]["content"]
        if messages[-1]["role"] == "tool":
            assert messages[-1]["tool_call_id"] == sku
            assert json.loads(messages[-1]["content"]) == {"status":"SUCCESS", "issue":None, "data":{"sku": sku}}
            return ChatCompletionMessage(role="assistant", content="DONE")
        return ChatCompletionMessage(role="assistant", tool_calls=[
            dict(id=sku, type="function", function=dict(name="stock", arguments=json.dumps({"sku": sku})))
        ])

    tools = {"stock": Tool(StockArgs, "查询库存", lookup)}
    results = await asyncio.gather(*(
        run_readonly(sku, "查库存", tools, complete, lambda stop: Stop(stop.reason, "完成"))
        for sku in ("A", "B")
    ))
    for result in results:
        assert result == dict(answer="完成", stop_reason="done", model_calls=2, tools=["stock"])
