"""固定第三访的首个真实工具调用，离线替换私有存档。只检验执行器，不让模型重答。"""

from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from pydantic import ValidationError

from evaluation.open_user.run import (
    ChatSessions,
    PlanMemory,
    build,
    loop,
    market,
    mutate,
    saved_plan,
)

# isort: split
from app.tools.memory import Resume


async def execute(store, question, arguments, plan):
    with TemporaryDirectory() as folder:
        owner = "counterfactual"

        async def identity():
            return owner

        db = ChatSessions(Path(folder) / "plans.sqlite")
        if plan:
            saved_plan.update(db, owner, operation="save", conditions=plan)
        store.start(20, {})
        async with httpx.AsyncClient(
            base_url="https://synthetic.invalid", transport=httpx.MockTransport(store.serve)
        ) as client:
            shop = loop.Shopping(client, True, None, [])
            shop.question = question
            memory = PlanMemory(db, identity, shop)
            memory.attach()
            answer = await memory.recommend(arguments)
            after = saved_plan.update(db, owner)
            assert (after and after["conditions"]) == plan and shop.action is None
            return answer, shop.cards, saved_plan.extract(shop.context)


async def audit(people, rows):
    from evaluation.open_user.report import snapshot, target

    cases = {r["id"]: r for r in rows}
    stats = Counter(profiles=len(people), attempted=0, paired=0, empty=0)
    with ExitStack() as stack:
        loop.offline_store(stack, original=False)
        for person in people:
            row = cases[person["id"] + "-checked"]
            visit = row["visits"][2]
            first = next((t for t in visit["events"] if t["event"] == "say"), None)
            if not first:
                continue
            decision = row["calls"][first["start"]]
            name, args = loop.first_call(decision["message"])
            if name != "recommend_saved" or decision["policy"] != "auto" or len(decision["available"]) < 2:
                continue
            stats["attempted"] += 1
            try:
                arguments = Resume.model_validate(args)
            except ValidationError:
                continue
            c = build(person)
            store = market(c)
            mutate(c, store)
            base = c["rules"]
            # 只交换两项偏好的先后次序，预算、过滤条件和目录不动。
            swapped = dict(base, preferences=base["preferences"][::-1])
            outcomes = []
            for plan in (base, swapped, None):
                answer, cards, rules = await execute(store, first["q"], arguments, plan)
                if plan is None:
                    stats["empty"] += int(not cards and not rules and answer.reason == "empty")
                    continue
                winner = target(dict(c, rules=plan), store.items, plan["budget_yuan"])
                ok = (
                    answer.reason == "answered"
                    and rules == plan
                    and len(cards) == 1
                    and cards[0]["sku"] == winner
                    and snapshot(cards[0], store.items)
                )
                outcomes.append((winner, ok))
            if outcomes[0][0] != outcomes[1][0]:
                stats["different_target"] += 1
                stats["paired"] += int(all(ok for _, ok in outcomes))
            else:
                stats["same_target"] += 1
                stats["stable"] += int(all(ok for _, ok in outcomes))
    return dict(stats)
