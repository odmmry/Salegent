"""只读任务运行时。每次运行独立管理消息、调用预算和去重记录。"""
import asyncio
import json
from time import perf_counter
from app.infrastructure import observability as obs
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.skills.registry import TurnSkills

from openai import OpenAIError
from pydantic import BaseModel, ConfigDict, ValidationError

from app.memory.compression import BudgetExceeded, fit_request
from app.rag.evidence import evidence_packet
from app.runtime import stream
from app.runtime.repair import Repairs
from app.runtime.tool_result import Feedback, Status, Stop, ToolResult


def compact_schema(schema):
    """移除自动生成的标题。保留字段名、枚举、默认值、引用及所有校验条件。"""
    if isinstance(schema, list):
        return [compact_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    return {k: ({name: compact_schema(item) for name, item in v.items()}
                if k in {"properties", "$defs"} else compact_schema(v))
            for k, v in schema.items() if k != "title"}


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


@dataclass(frozen=True)
class Tool:
    """工具定义同时用于生成模型可见的说明和校验实际调用。"""
    args: type[Arguments]
    description: str
    execute: Callable[..., Awaitable[dict | Stop | Feedback]]
    allowed: Callable[..., bool] | None = None
    repair_args: bool = False
    followup: dict[str, "Tool"] | None = None
    stage_prompt: str | None = None
    available: Callable[[], bool] | None = None
    repeat_hint: Callable[[ToolResult], str | None] | None = None

    # 仅供服务端校验原话。不能从拼接页面、摘要和会话数据后的模型消息反推用户请求。
    validation_context: dict | None = field(default=None, repr=False)

    schema_view: Callable[[dict], dict] | None = None

    async def invoke(self, args: Arguments) -> ToolResult:
        return ToolResult.from_output(await self.execute(args))

    def schema(self, name):
        spec = {"type": "function", "function": {
            "name": name, "description": self.description,
            "parameters": compact_schema(self.args.model_json_schema()),
        }}
        return self.schema_view(spec) if self.schema_view else spec


async def run_readonly(question, prompt, tools: dict[str, Tool], complete, render,
                       *, history=(), check_text=None, seconds=30, max_rounds=4,
                       combine_calls=None, skills: "TurnSkills | None" = None,
                       repair_actions: Callable[[], set[str]] | None = None,
                       pending_output: Callable[[], str | None] | None = None):
    """每轮最多一个动作或一组已验证的并行读取。普通结果与可恢复问题交回模型，只有 Stop 直接收尾。"""
    messages = [dict(role="system", content=prompt), *history, dict(role="user", content=question)]
    seen = set()
    last_key = None
    trace = []
    rounds = 0
    repairs = Repairs(max_rounds)
    next_actions = None
    selecting_evidence = False
    original_tools = tools
    feedback = None
    current_prompt = prompt

    def repair(hint, reason):
        """只重做尚未通过校验的模型输出，不重试已执行的业务动作。"""
        allowed = repairs.request(reason, rounds)
        if allowed:
            messages[0] = dict(role="system", content=current_prompt + "\n上次输出未通过校验。" + hint)
        return allowed

    def finish(stop):
        result = render(stop)
        direct = stop.reason == "done" and stop.answer and result.answer == stop.answer
        reason = feedback.reason if feedback and direct else result.reason
        repairs.finish(reason, rounds)
        obs.event("rendered", reason=stop.reason, final_reason=reason,
                  source="model" if direct else "program")
        return dict(answer=result.answer, stop_reason=reason, model_calls=rounds, tools=trace)

    try:
        async with asyncio.timeout(seconds):
            for rounds in range(1, max_rounds + 1):
                # 只向模型提供当前真正可用的动作，执行时使用同一个集合。
                available = {k: t for k,t in tools.items() if t.available is None or t.available()}
                # 只收窄补正这一轮。取交集，不能重新打开已失效或当前账号无权使用的工具。
                if next_actions is not None:
                    available = {k: t for k, t in available.items() if k in next_actions}
                    next_actions = None
                # 只在首次自由决策提供目录。读手册仍占用原有轮次、超时和 Token 预算。
                if skills and skills.can_load and rounds == 1 and max_rounds > 1:
                    available["load_skill"] = skills.loader()
                schemas = [tool.schema(name) for name, tool in available.items()]
                # 临时拼装以免多轮重复叠加，选证阶段只使用独立的核对提示。
                request = list(messages)
                if skills and skills.active and not selecting_evidence:
                    system = dict(role="system", content=messages[0]["content"] + skills.instructions())
                    request = [system, *messages[1:]]
                batch = fit_request(request, schemas, len(history))
                if batch is None:
                    return finish(Stop("limit", "本次资料过多，请缩小查询范围后再试。"))
                # 记录实际送入模型的历史量，不能用数据库中的轮数代替。
                dropped = len(messages) - len(batch)
                obs.event("model_input", round=rounds, history_turns=(len(history)-dropped)//2,
                          dropped_turns=dropped//2, available_tools=len(schemas))
                run = stream.current.get()
                if run:
                    await run.clear()
                # 摘要、证据选择和工具后的业务结论绝不转发模型片段。
                gate = stream.preview_check.set(
                    (lambda text: check_text(text, feedback))
                    if run and check_text and not trace and not selecting_evidence and not repairs.used else None
                )
                try:
                    message = await complete(batch, schemas)
                    # 纠正提示只约束这一轮，不能残留到后续工具阶段。
                    if repairs.used:
                        messages[0] = dict(role="system", content=current_prompt)
                finally:
                    stream.preview_check.reset(gate)
                calls = message.tool_calls or []
                if not calls:
                    text = (message.content or "").strip()
                    obs.event("model_reply", kind="empty" if not text else "done" if text == "DONE" else "text")
                    # 本轮缺少约定的结构化结果时只补正一次，沿用同一超时和轮数预算。
                    if selecting_evidence:
                        if repair("请使用 cite_guide 提交每一项的编号。无依据的项将 ids 留空，禁止直接回复。", "missing_citation"):
                            continue
                        return finish(Stop("clarify", "未能确认回答所需的依据，请补充想核对的具体条件。"))
                    hint = pending_output() if pending_output else None
                    if hint:
                        if repair(hint, "missing_cards"):
                            next_actions = repair_actions() if repair_actions else None
                            continue
                        return finish(Stop("missing_cards", "本次未能生成可核对的商品卡片，请重新查询。"))
                    if text and check_text and (problem := check_text(text, feedback)):
                        if repair(problem, "unverified_claim"):
                            continue
                        return finish(Stop("unverified"))
                    return finish(Stop("done", text if text and text != "DONE" else None))
                # 多次选证或重复检索只补正一次。其他越界动作仍直接拒绝，不执行也不回显参数。
                if selecting_evidence and all(c.type == "function" and c.function.name in
                                               {"search_guide", "search_support", "cite_guide"} for c in calls) and (
                        len(calls) > 1 or calls[0].function.name in {"search_guide","search_support"}):
                    hint = ("用 items 覆盖本次每个待核对项，无依据的项将 ids 留空。"
                            if "items" in tools["cite_guide"].args.model_fields else
                            "仅用 ids 提交直接依据的编号，无依据时提交空数组。")
                    if repair("只调用一次 cite_guide。" + hint, "citation_shape"):
                        continue
                    return finish(Stop("clarify", "未能确认回答所需的依据，请补充想核对的具体条件。"))
                if len(calls) == 1 and calls[0].type == "function":
                    call = calls[0]
                    name, raw = call.function.name, call.function.arguments
                else:
                    combined = combine_calls(calls, available) if combine_calls else None
                    if not combined:
                        obs.event("tool_rejected", reason="call_shape")
                        return finish(Stop("invalid_call"))
                    name, raw = combined
                    obs.event("calls_grouped", count=len(calls))
                tool = available.get(name)
                if tool is None:
                    obs.event("tool_rejected", reason="unknown_tool")
                    return finish(Stop("invalid_call"))
                try:
                    args = tool.args.model_validate_json(raw, context=tool.validation_context)
                except ValidationError as exc:
                    # 只反馈注册过的参数名。未知字段名、值和原始校验异常都可能携带私有数据。
                    error = exc.errors(include_input=False, include_url=False)[0]
                    loc = error["loc"]
                    field = loc[0] if loc and loc[0] in tool.args.model_fields else "schema"
                    # 数组超长时给出可执行的约束，不能让模型反复猜测类型或字段名。
                    maximum = error.get("ctx", {}).get("max_length")
                    if field == "request_quote":
                        hint = ("重新找订单缺少本轮原话依据。历史请求已结束。仅用户明确要求补查时用 retry_order_checks，"
                                "若本轮与订单无关，直接处理新消息，不要主动查询。")
                    elif error["type"] == "too_long" and type(maximum) is int:
                        hint = f"{name} 的 {field} 超过长度上限 {maximum}。"
                        if selecting_evidence and "ids" in loc:
                            hint += f"只提交最直接回答原问题的 1 到 {maximum} 个编号，去掉仅相关的旁证。若无法完整回答，提交空数组。"
                    else:
                        hint = f"{name} 的 {field} 不符合工具定义。请按定义重新生成参数，只用允许的字段、类型与枚举值。"
                    obs.event("tool_rejected", reason="invalid_args", tool=name, field=field)
                    if tool.repair_args and repair(hint, "invalid_args"):
                        # 已有候选、待选证或待补查时不能借纠错改换业务目标。
                        if selecting_evidence or name in {"show_products", "decide_shortlist", "retry_order_checks"}:
                            next_actions = {name}
                        continue
                    if selecting_evidence:
                        return finish(Stop("clarify", "未能选出足够明确的依据，请先确认最想核对的一项要求。"))
                    return finish(Stop("invalid_call"))
                if tool.allowed and not tool.allowed(args):
                    obs.event("tool_rejected", reason="not_allowed")
                    return finish(Stop("invalid_call"))
                key = (name, args.model_dump_json())
                if key in seen:
                    obs.event("tool_rejected", reason="duplicate", tool=name)
                    if selecting_evidence:
                        return finish(Stop("clarify", "这次找到的资料不足以核实全部要求。能否补充具体的使用环境或厂商说明？"))
                    # 仅对同一次已成功查询且仍有待交付候选的重复请求复用只读结果。
                    if last_key == key and name == "catalog" and not feedback and pending_output and repair_actions:
                        hint = pending_output()
                        if hint and repair(hint, "duplicate_catalog"):
                            next_actions = repair_actions()
                            continue
                    # 已有可展示的观察时，允许工具要求模型直接收尾。复用原回执，不重放调用。
                    if feedback and last_key == key and tool.repeat_hint:
                        hint = tool.repeat_hint(feedback)
                        if hint and repair(hint, "repeat_with_result"):
                            next_actions = set()
                            continue
                    return finish(Stop("repeat"))
                last_key = key
                seen.add(key)
                obs.event("tool_selected", tool=name, round=rounds)
                # 对外 tools 是已执行的业务动作。加载轨迹单独记录，不能影响订单指代与历史。
                if name != "load_skill":
                    trace.append(name)
                start = perf_counter()
                outcome = "error"
                status = "ERROR"
                try:
                    await stream.tool_progress(name)
                    result = await tool.invoke(args)
                    if name == "catalog" and result.data.get("products"):
                        await stream.candidates(len(result.data["products"]))
                    status = result.status.value
                    if result.status != Status.UNAVAILABLE:
                        outcome = "success"
                finally:
                    obs.observe(obs.tools, start, outcome, details={"result_status": status, "round": rounds}, tool=name)
                if result.final:
                    return finish(result.final)
                if len(calls) != 1:
                    # 组合调用只允许终止型读取，不能给多个调用 ID 回填同一条观察。
                    return finish(Stop("invalid_call"))
                # 检索到证据后仅开放选证。没有证据时回到当前身份可用的工具集合。
                feedback = result if result.issue else None
                if feedback:
                    obs.event("tool_feedback", tool=name, reason=feedback.issue)
                    if feedback.issue == "invalid_retry_scope" and name == "retry_order_checks":
                        if not repair("按工具返回的可选范围核对本次要求。不得扩大查询，范围不符请澄清。", "invalid_retry_scope"):
                            return finish(Stop("clarify", "请确认要补查的项目。"))
                        next_actions = {name}
                    if feedback.issue == "invalid_selection" and name in ("show_products", "decide_shortlist") and repair_actions:
                        if not repair("依照工具反馈修正卡片，只从已核对的候选中选择。", "invalid_selection"):
                            return finish(Stop("missing_cards", "暂未能核对商品与展示顺序，请重新选择。"))
                        next_actions = {name}
                    if selecting_evidence:
                        # 已被选证步骤拒绝的正文不能成为下一步自由回答的材料。保留工具消息配对。
                        # 补查可能有两批资料。退回澄清前同时移除两批原文。
                        for i in range(len(messages)-1, 0, -2):
                            if messages[i].get("role") != "tool":
                                break
                            last = messages[i-1].get("tool_calls", [])
                            if not last or last[0]["function"]["name"] not in {"search_guide", "search_support", "cite_guide"}:
                                break
                            messages[i] = {**messages[i], "content": json.dumps(ToolResult(Status.SUCCESS, {"cited": 0, **evidence_packet()}).observation())}
                        tools = original_tools
                        current_prompt = prompt
                        messages[0] = dict(role="system", content=prompt)
                        selecting_evidence = False
                elif tool.followup is not None:
                    tools = tool.followup
                    # 选证只需要原问题、候选和核对约束，不携带下单、售后等无关任务说明。
                    if len(tools) == 1:
                        current_prompt = next(iter(tools.values())).stage_prompt or prompt
                        messages[0] = dict(role="system", content=current_prompt)
                    selecting_evidence = True
                if skills and not selecting_evidence and rounds < max_rounds:
                    skills.follow(name)
                messages.extend([
                    message.model_dump(exclude_none=True),
                    dict(role="tool", tool_call_id=call.id, content=json.dumps(result.observation(), ensure_ascii=False)),
                ])
            return finish(Stop("limit"))
    except BudgetExceeded:
        rounds -= 1
        return finish(Stop("limit", "本轮处理的信息较多，已暂停。可以把问题拆开，先核对其中一项。"))
    except TimeoutError:
        return finish(Stop("timeout"))
    except OpenAIError:
        return finish(Stop("model_error"))
    finally:
        repairs.finish("interrupted", rounds)
