"""额外干预实验。每对共享一次独立生成的开场，只把性能首选改价一元。"""

import argparse
import asyncio
import json
import sys
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evaluation.autonomy.report import snapshot
from evaluation.renewal.cases import TYPES, case, market
from evaluation.renewal.report import bill
from evaluation.renewal.run import (
    ARCHIVE,
    ChatSessions,
    FixedClock,
    Trace,
    customer,
    loop,
    orchestration,
    turn,
)


def plan(i, above):
    c = case("intact", i)
    c.update(group="switch", seed="fork-" + str(i))
    title, base, a, _b = TYPES[c["cat"]]
    delta = 47 + i * 19
    strict = i % 2 == 1
    cap = ("严格少于" if strict else "不超过") + str(delta) + "元"
    c["goal"] = (
        f"新的单品采购，不用过去的记录。你只比较在售{title}里最便宜的和{a[1]}最高的两种选法。只有后者比前者贵的金额{cap}才选后者，否则选最低价。这次希望直接拿到胜者的一张商品卡。第一条消息请讲全需求，尤其说清等号算不算。"
    )
    store = market(c)
    pool = [x for x in store.items.values() if x["category"] == c["cat"]]
    for j, x in enumerate(pool):
        x["price"] = base + (delta - int(strict) + int(above) if j == 1 else j * 150)
        x["specs"][a[0]] = a[3] + a[4] * [1, 8, 5, 6, 4, 3][j]
    low = min(pool, key=lambda x: x["price"])
    high = max(pool, key=lambda x: x["specs"][a[0]])
    diff = high["price"] - low["price"]
    return c, store, high if (diff < delta if strict else diff <= delta) else low


async def run(path, live=False, observed=False):
    if live and (path.resolve() == ARCHIVE.resolve() or ARCHIVE.resolve() in path.resolve().parents):
        raise ValueError("请另存")
    with ExitStack() as stack:
        loop.offline_store(stack, original=False)
        stack.enter_context(patch.object(orchestration, "datetime", FixedClock))

        prior = {x["id"]: x for x in loop.b.read(path / "switch.jsonl")} if observed else {}

        async def execute(job, old, session):
            trace = Trace(old, session, prior[job["id"]]["calls"] if observed else [])
            i = job["i"]
            c, _, _ = plan(i, False)
            text = await trace.send(customer(c, 0, [], None), "customer")
            q = json.loads(text["content"])["next"]
            if observed and trace.calls[0].get("reused") != 0:
                raise ValueError("顾客首句不相同")
            events = []
            for above in [False, True]:
                for arm in (
                    ["observed"]
                    if observed
                    else ["control", "branches"]
                    if (i + above) % 2
                    else ["branches", "control"]
                ):
                    _, store, expected = plan(i, above)
                    with TemporaryDirectory() as root:
                        db = ChatSessions(Path(root) / "session.sqlite")
                        async with httpx.AsyncClient(
                            base_url="https://synthetic.invalid", transport=httpx.MockTransport(store.serve)
                        ) as http:
                            _, row = await turn(q, None, arm, db, store, http, trace)
                    correct = (
                        len(row["cards"]) == 1
                        and row["cards"][0]["sku"] == expected["sku"]
                        and snapshot(row["cards"][0], store.items)
                        and not row["action"]
                        and not row["memory"]
                    )
                    events.append({"arm": arm, "above": above, "correct": bool(correct), "row": row})
            result = {"id": job["id"], "events": events, "calls": trace.calls}
            if old and old != result:
                raise ValueError("干预轨迹不同")
            return result

        return await loop.batch(
            [{"id": f"flip{i + 1}", "i": i} for i in range(8)],
            path / ("observed.jsonl" if observed else "switch.jsonl"),
            execute,
            live,
            parallelism=5,
        )


def summary(rows):
    out = {}
    for arm in ("observed",) if rows[0]["events"][0]["arm"] == "observed" else ("control", "branches"):
        scores = []
        calls = []
        selected = 0
        for r in rows:
            flags = []
            for e in r["events"]:
                if e["arm"] != arm:
                    continue
                t = e["row"]
                flags.append(e["correct"])
                selected += t["tools"] == ["probe_rankings", "choose_ranking"]
                calls.extend(r["calls"][t["start"] : t["start"] + t["count"]])
            scores.append(flags)
        out[arm] = {
            "scores": scores,
            "right": sum(map(sum, scores)),
            "pairs": sum(map(all, scores)),
            "decisions": selected,
            "requests": len(calls),
            "reused": sum("reused" in t for t in calls),
            **loop.usage(calls),
        }
    out["customer"] = bill(rows)["customer"]
    return out


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--live", type=Path)
    p.add_argument("--observed", action="store_true")
    args = p.parse_args()
    print(
        json.dumps(
            summary(asyncio.run(run(args.live or ARCHIVE, bool(args.live), args.observed))),
            indent=2,
            sort_keys=True,
        )
    )
