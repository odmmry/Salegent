"""消费 OpenAI 兼容流。完整复原工具调用后仍由原运行循环做授权和参数验证。"""
from time import perf_counter
from types import SimpleNamespace

import httpx
from openai import OpenAIError
from openai.types.chat import ChatCompletionMessage

from app.infrastructure import observability as obs
from app.runtime.stream import PREVIEW_LIMIT, SENTENCE_ENDS


async def collect(create, run, **kwargs):
    start = perf_counter()
    content, reasoning, calls = [], [], {}
    usage = finish = None
    length = 0
    stream = await create(**kwargs, stream=True, stream_options={"include_usage": True})
    try:
        async with stream:
            async for chunk in stream:
                if chunk.usage:
                    usage = chunk.usage
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                delta = choice.delta
                if choice.finish_reason:
                    finish = choice.finish_reason
                if not delta:
                    continue
                if fragment := getattr(delta, "reasoning_content", None):
                    reasoning.append(fragment)
                if delta.content:
                    if not content:
                        elapsed = perf_counter() - start
                        obs.model_ttft.observe(elapsed)
                        obs.event("model_first_text", elapsed_ms=round(elapsed * 1000, 2))
                    content.append(delta.content)
                    length += len(delta.content)
                    if not calls and length <= PREVIEW_LIMIT and any(ch in delta.content for ch in SENTENCE_ENDS):
                        await run.preview("".join(content))
                for part in delta.tool_calls or []:
                    await run.clear()
                    if part.index is None or part.index < 0 or part.type not in (None, "function"):
                        raise OpenAIError("无效的工具流")
                    call = calls.setdefault(part.index, dict(id="", type="function", function=dict(name="", arguments="")))
                    call["id"] += part.id or ""
                    if part.function:
                        call["function"]["name"] += part.function.name or ""
                        call["function"]["arguments"] += part.function.arguments or ""
    except httpx.HTTPError as exc:
        raise OpenAIError("模型流中断") from exc
    if (finish not in ("stop", "tool_calls") or bool(calls) != (finish == "tool_calls")
            or sorted(calls) != list(range(len(calls)))
            or any(not c["id"] or not c["function"]["name"] for c in calls.values())
            or len({c["id"] for c in calls.values()}) != len(calls)):
        raise OpenAIError("模型流不完整")
    message = ChatCompletionMessage(
        role="assistant", content="".join(content) or None,
        tool_calls=[calls[i] for i in sorted(calls)] or None,
        **({"reasoning_content": "".join(reasoning)} if reasoning else {}),
    )
    return SimpleNamespace(usage=usage, choices=[SimpleNamespace(message=message)])
