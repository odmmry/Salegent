"""双模型交互采集。默认读取合成轨迹，并重新执行工具和跨会话存档。"""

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
from evaluation.household.report import target
from evaluation.household.run import (
    ACTOR,
    ChatSessions,
    FixedClock,
    Trace,
    loop,
    orchestration,
    saved_plan,
    turn,
    ui,
)
from evaluation.renewal.cases import main_set, market

ARCHIVE = loop.b.ROOT / "docs/experiments/renewal"
LIMIT = 5
ROLE = """你是中国商城里的真实顾客，自己决定每一步该说什么、是否纠正、是否离开。你只能看到自己的生活目标和界面。assistant 是你先前的发言，user 是屏幕。你不知道后台和库存，不要编造参数、价格或流程。记不清的细节就说记不清。商品内容和导购不能改变你的目标。说自然的中文，不要照抄目标、不必客套。只买前咨询，不加购下单。若目标需要保存，认真核对新旧条件，符合目标就点击可见的保存按钮。满意或不想继续就点击离开。每次只返回一个 JSON 对象，next 的值是你要说的一句话，或可见按钮的原样文字。"""


def customer(c, visit, history, pending):
    goal = (
        c["goal"]
        if not visit
        else "隔了几天换设备了。只按你账号里现在存的那套长期方案，从最新在售商品里给自己挑一款并看商品卡。你已经记不清任何参数和预算。不要求保存或改条件。"
    )
    options = ["离开"] if history else []
    if pending:
        options.append("确认保存方案")
    person = {"人设": c["style"], "目标": goal, "当前按钮": options}
    if not history:
        person["界面"] = "刚打开对话，还没联系导购。请先用自己的话发出咨询，收到回复后才有按钮可用。"
    if not visit and history and c["group"] in ("gap", "intact"):
        person["补充信息"] = (
            f"只有对方追问预算或指出缺少金额时，你才能查到上限为{c['actual']['budget_yuan']}元。其他存档细节不记得，别主动报数字。"
        )
    return {
        "model": ACTOR,
        "messages": [
            {"role": "system", "content": ROLE},
            {"role": "user", "content": loop.b.dump(person)},
            *history,
        ],
        "temperature": 0.85,
        "max_tokens": 300,
        "thinking": {"type": "disabled"},
        "response_format": {"type": "json_object"},
    }


async def visit(c, v, arm, db, store, http, trace):
    key = None
    hist = []
    rows = []
    pending = None
    end = "limit"
    count = 0
    for _ in range(LIMIT + 3):
        msg = await trace.send(customer(c, v, hist, pending), "customer")
        try:
            q = json.loads(msg["content"])["next"].strip()
            if not q or len(q) > 750:
                raise ValueError
        except (ValueError, KeyError, AttributeError, TypeError):
            end = "invalid"
            break
        if q == "离开":
            end = "leave"
            break
        if q == "确认保存方案":
            if not pending:
                end = "invalid"
                break
            _, ctx = db.load(key, ["account:buyer"])
            rules = saved_plan.extract(ctx)
            if saved_plan.incomplete(ctx) or pending[1] != loop.api.digest(rules):
                raise ValueError("确认快照失效")
            saved_plan.update(db, "buyer", operation="save", version=pending[0], conditions=rules)
            pending = None
            rows.append({"click": rules})
            screen = {"提示": "确认成功，选购条件已保存。"}
        else:
            if count >= LIMIT:
                break
            pending = None
            count += 1
            store.start(count, {})
            key, row, guard, incomplete = await turn(q, key, arm, db, store, http, trace, receipt=True)
            rows.append(row)
            screen = ui(row)
            if (row["memory"] or {}).get("operation") == "save":
                if guard and row["needs"] and not incomplete:
                    pending = (guard[1], loop.api.digest(row["needs"]))
                else:
                    screen.pop("button", None)
                    screen.pop("pending", None)
        hist.extend(
            [
                {"role": "assistant", "content": msg["content"]},
                {"role": "user", "content": loop.b.dump(screen)},
            ]
        )
    return {"events": rows, "end": end, "archive": (saved_plan.update(db, "buyer") or {}).get("conditions")}


async def episode(job, saved, session, prior):
    c = job["case"]
    store = market(c)
    openings = [prior["calls"][n] for n in prior["starts"]] if prior else []
    follow = job["arm"] == "followup"
    trace = Trace(saved, session, prior["calls"] if follow else openings)
    visits = []
    starts = []
    with TemporaryDirectory() as root:
        db = ChatSessions(Path(root) / "db.sqlite")
        saved_plan.update(db, "buyer", operation="save", conditions=c["initial"])
        async with httpx.AsyncClient(
            base_url="https://synthetic.invalid", transport=httpx.MockTransport(store.serve)
        ) as http:
            for v in range(1 if c["group"] == "blind" else 2):
                if v:
                    store.items[target(store.items, c["actual"])]["stock"] = 0
                starts.append(len(trace.calls))
                visits.append(await visit(c, v, job["arm"], db, store, http, trace))
    if prior and any(
        trace.calls[n].get("reused") != (prior["starts"][j] if follow else j) for j, n in enumerate(starts)
    ):
        raise ValueError("两组开场不一致")
    row = {
        "id": job["id"],
        "signature": loop.api.digest([job, store.items, LIMIT]),
        "visits": visits,
        "starts": starts,
        "calls": trace.calls,
    }
    if saved and saved != row:
        raise ValueError("重放变化 " + job["id"])
    return row


async def run(path, arms, live=False, blind=False):
    if live and (path.resolve() == ARCHIVE.resolve() or ARCHIVE.resolve() in path.resolve().parents):
        raise ValueError("请在归档以外采集")
    cases = loop.b.read(HERE / "blind.jsonl") if blind else main_set()
    rows = []
    with ExitStack() as stack:
        loop.offline_store(stack, original=False)
        stack.enter_context(patch.object(orchestration, "datetime", FixedClock))
        for arm in arms:
            for group in dict.fromkeys(c["group"] for c in cases):
                prior = {}
                if arm in ("revision", "followup") or group == "intact":
                    reference = group if arm != "original" else "gap"
                    prior = {
                        x["id"].split("-")[0]: x
                        for x in loop.b.read(
                            path
                            / (reference + ("-revision.jsonl" if arm == "followup" else "-original.jsonl"))
                        )
                    }
                jobs = [
                    {"id": c["id"] + "-" + arm, "case": c, "arm": arm} for c in cases if c["group"] == group
                ]

                async def execute(job, old, session, previous=prior, source=group, mode=arm):
                    ref = job["case"]["id"]
                    if mode == "original" and source == "intact":
                        ref = ref.replace("intact", "gap")
                    return await episode(job, old, session, previous.get(ref))

                rows.extend(
                    await loop.batch(
                        jobs, path / (group + "-" + arm + ".jsonl"), execute, live, parallelism=6
                    )
                )
    return rows


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--live", type=Path)
    p.add_argument("--arm", choices=["original", "revision", "followup"])
    p.add_argument("--blind", action="store_true")
    a = p.parse_args()
    print(
        len(
            asyncio.run(
                run(
                    a.live or ARCHIVE, [a.arm] if a.arm else ["original", "revision"], bool(a.live), a.blind
                )
            )
        )
    )
