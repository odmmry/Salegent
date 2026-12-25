"""模型工具参数、调用重试及用量归一化。"""
import asyncio
from app.infrastructure import observability as obs

from openai import APIConnectionError, InternalServerError

def tool_options(model, tools, *, after_citation=False, confirmed_search=False):
    """一般对话由模型自主选择。仅在选证、补卡或用户点击确认的选购流程中限定下一步。"""
    if not tools:
        return {}
    options = {"tools": tools}
    # 仅当运行时已经收窄到结构化交付动作时强制选工具。补卡仍允许明确选购的顾客预览。
    names = {tool["function"]["name"] for tool in tools}
    if (names in ({"cite_guide"}, {"show_products"}, {"show_products", "prepare_purchase"})
            or confirmed_search and names == {"catalog"}):
        options["tool_choice"] = "required"
    # 选证时禁用思考。若选证后继续调用，不能切回要求所有历史工具调用都有思考字段的模式。
    if model.startswith("deepseek-") and (after_citation or confirmed_search or "tool_choice" in options):
        options["extra_body"] = {"thinking": {"type": "disabled"}}
    return options


def reported_usage(usage):
    """归一化供应商上报的输入缓存命中量。未上报时不能算成零命中。"""
    totals = dict(input_tokens=usage.prompt_tokens, output_tokens=usage.completion_tokens)
    cached = getattr(usage, "prompt_cache_hit_tokens", None)
    if cached is None:
        cached = getattr(getattr(usage, "prompt_tokens_details", None), "cached_tokens", None)
    if type(cached) is int and 0 <= cached <= usage.prompt_tokens:
        totals["cached_input_tokens"] = cached
    return totals


async def infer(create, **kwargs):
    """只重试因连接中断、超时或上游 5xx 失败的推理。复用同一工具观察，不重放已调用工具。"""
    try:
        return await create(**kwargs)
    except (APIConnectionError, InternalServerError) as exc:
        obs.event("inference_retry", reason=type(exc).__name__)
        await asyncio.sleep(0.35)
        return await create(**kwargs)
