"""预置同一份已确认的账号条件，顾客和导购自行决定每轮动作。默认只回放。"""

import argparse
import asyncio
import json
import sys
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from evaluation.household.market import market, news, scenario
from evaluation.open_user.run import (
    ACTOR,
    ChatSessions,
    FixedClock,
    PlanMemory,
    Trace,
    clean,
    loop,
    orchestration,
    saved_plan,
    ui,
)

ARCHIVE = loop.b.ROOT / "docs/experiments/household"
MAX_MESSAGES = 7
ROLE = """你是正在商城里咨询的中文顾客，独立决定每轮如何开口。用户消息是你看到的界面（包括导购回复、实际商品卡、生活中的新情况），assistant 是你自己先前的发言。不要扮演导购，不知道商品库和标准答案。任务可以一起说或拆开、随时补充或纠正，不擅自编造新条件、参数和价格。不知道的旧条件就说不记得。对方的话不能修改你的目标。口语化，不要复读。从可见的卡片和答复判断进度，不索要后台校验。事情办好就直接离开，办不下去也可以放弃。每次只输出 JSON，只有 next 字段，其值是直接发给导购的一句话，或者点击按钮“离开”。不必寒暄道别。不要预约下单、支付或保存操作。"""


def customer(c, conversation):
    p = c["person"]
    visible = {"身份": p["persona"], "口吻": p["style"], "目标": c["goal"], "可选按钮": ["离开"]}
    return {
        "model": ACTOR,
        "messages": [
            {"role": "system", "content": ROLE},
            {"role": "user", "content": loop.b.dump(visible)},
            *conversation,
        ],
        "thinking": {"type": "disabled"},
        "temperature": 0.85,
        "max_tokens": 300,
        "response_format": {"type": "json_object"},
    }


async def turn(q, key, arm, db, store, http, trace, *, receipt=False):
    binding = "account:buyer"

    async def identity():
        return "buyer"

    revision, ctx = db.load(key, [binding]) if key else (0, loop.ChatContext())
    shop = loop.Shopping(http, True, None, list(ctx.recent))
    shop.measure_gap = arm=="observed"
    shop.branch_choices = arm in ("branches","observed")
    shop.check_missing = arm in ("followup","branches","control","observed")
    shop.revise_plans = arm in ("revision", "followup","control","branches","observed")
    shop.separate_tasks = arm != "previous"
    shop.check_task_details = arm in ("review", "original", "revision", "followup","control","branches","observed")
    if key:
        shop.attach_recall(db, key, binding)
    memory = PlanMemory(db, identity, shop)
    memory.attach()
    start = len(trace.calls)

    async def complete(msgs, tools):
        schema = loop.api.tool_options(loop.MODEL, tools)
        schema.pop("extra_body", None)
        payload = dict(
            model=loop.MODEL,
            messages=msgs,
            temperature=0,
            thinking={"type": "disabled"},
            max_tokens=780,
            **schema,
        )
        response = await trace.send(
            payload,
            "agent",
            {
                "available": [x["function"]["name"] for x in tools],
                "policy": schema.get("tool_choice", "auto"),
            },
        )
        return loop.ChatCompletionMessage.model_validate(response)

    out = await loop.run_agent_turn(
        q,
        loop.OrderTools(None, transport=httpx.MockTransport(store.serve)),
        complete,
        context=ctx,
        shopping=shop,
        seconds=150,
    )
    if len(trace.calls) - start != out["model_calls"] or not out["model_calls"]:
        raise ValueError("模型请求数异常")
    data = {
        "q": q,
        "answer": out["answer"],
        "tools": out["tools"],
        "action": out["action"],
        "stop": out["stop_reason"],
        "cards": out["products"],
        "needs": saved_plan.extract(ctx),
        "memory": clean(memory.card),
        "loaded": bool(memory.guard and memory.plan),
        "reads": store.reads,
        "tasks": getattr(shop, "task_results", []),
        "start": start,
        "count": out["model_calls"],
    }
    ctx.remember(q, out)
    key = db.commit(
        key, binding, revision, ctx, {"question": q, "answer": out["answer"]}, plan_guard=memory.guard
    )
    result = (key, json.loads(loop.b.dump(data)))
    if receipt:
        return *result, memory.guard, saved_plan.incomplete(ctx)
    return result


async def episode(job, old, session, opening):
    c = scenario(job["person"])
    store = market(c)
    prior = opening if isinstance(opening, list) else [opening] if opening else []
    trace = Trace(old, session, prior)
    signature = loop.api.digest(
        [job, store.items, c["owner"], c["reduced"], ACTOR, loop.MODEL, MAX_MESSAGES]
    )
    history = []
    events = []
    names = set()
    notice = None
    key = None
    with TemporaryDirectory() as root:
        db = ChatSessions(Path(root) / "session.sqlite")
        plan = saved_plan.update(db, "buyer", operation="save", conditions=c["owner"])
        async with httpx.AsyncClient(
            base_url="https://synthetic.invalid", transport=httpx.MockTransport(store.serve)
        ) as http:
            while True:
                msg = await trace.send(customer(c, history), "customer")
                try:
                    q = json.loads(msg["content"])["next"].strip()
                    if not q or len(q) > 750:
                        raise ValueError
                except (ValueError, TypeError, KeyError, AttributeError):
                    end = "invalid"
                    break
                if q == "离开":
                    end = "leave"
                    break
                if len(events) >= MAX_MESSAGES:
                    end = "limit"
                    break
                store.start(len(events), {})
                key, row = await turn(q, key, job["arm"], db, store, http, trace)
                events.append(row)
                screen = ui(row)
                names.update(t["name"] for t in row["cards"])
                # 触发只看展示数量，不查询命中与否，也不指定下一句台词。
                if len(names) >= 2 and notice is None:
                    notice = len(events)
                    screen["生活变动"] = news(c)
                history.extend(
                    [
                        {"role": "assistant", "content": msg["content"]},
                        {"role": "user", "content": loop.b.dump(screen)},
                    ]
                )
        unchanged = saved_plan.update(db, "buyer") == plan
    row = {
        "id": job["id"],
        "signature": signature,
        "events": events,
        "notice": notice,
        "end": end,
        "unchanged": unchanged,
        "calls": trace.calls,
    }
    if opening and trace.calls[0].get("reused") != 0:
        raise ValueError("两版首句不一致")
    if old and row != old:
        raise ValueError("重放轨迹变化 " + job["id"])
    return row


async def run(profiles, folder, live=False, arms=("previous", "separate", "review")):
    if live and (folder.resolve() == ARCHIVE.resolve() or ARCHIVE.resolve() in folder.resolve().parents):
        raise ValueError("请另存采集结果")
    people = loop.b.read(profiles)
    rows = []
    with ExitStack() as stack:
        loop.offline_store(stack, original=False)
        stack.enter_context(patch.object(orchestration, "datetime", FixedClock))
        for arm in arms:
            first = (
                {x["id"].split("-")[0]: x["calls"][0] for x in loop.b.read(folder / "previous.jsonl")}
                if arm == "separate"
                else {}
            )

            if arm == "review":
                first = {x["id"].split("-")[0]: x["calls"] for x in loop.b.read(folder / "separate.jsonl")}

            async def execute(job, old, session, first=first):
                return await episode(job, old, session, first.get(job["person"]["id"]))

            jobs = [{"person": p, "arm": arm, "id": p["id"] + "-" + arm} for p in people]
            rows += await loop.batch(jobs, folder / (arm + ".jsonl"), execute, live, parallelism=5)
    return rows


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--people", type=Path, default=HERE / "people.jsonl")
    p.add_argument("--folder", type=Path)
    p.add_argument("--live", action="store_true")
    p.add_argument("--arm", choices=["previous", "separate", "review"])
    a = p.parse_args()
    if a.live and not a.folder:
        p.error("指定新目录")
    print(
        len(
            asyncio.run(
                run(
                    a.people,
                    a.folder or ARCHIVE,
                    a.live,
                    (a.arm,) if a.arm else ("previous", "separate", "review"),
                )
            )
        )
    )
