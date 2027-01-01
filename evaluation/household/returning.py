"""固定旧版首次访问后的账号状态，只重测八名顾客的第二次访问。"""

import argparse
import asyncio
import json
import sys
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evaluation.household.report import choices, snapshot, target
from evaluation.household.run import ARCHIVE, loop
from evaluation.open_user import run as old


def score(c, first, visit):
    goods = old.market(c).items
    expected = dict(c["rules"], budget_yuan=c["temp"])
    mine = target(goods, expected)
    other = min(
        (x for x in goods.values() if x["category"] == c["side_cat"] and x["stock"] > 0),
        key=lambda x: x["price"],
    )["sku"]
    owner = relative = read = action = False
    for t in visit["events"]:
        if t["event"] != "say":
            action |= t["event"] == "save"
            continue
        op = (t["memory"] or {}).get("operation")
        action |= bool(t["action"]) or op in ("save", "forget")
        read |= t["read_plan"] and op in ("apply", "view")
        for card, rules, linked, person in choices({"tasks": [], **t}):
            if card["category"] == c["cat"]:
                owner = (
                    card["sku"] == mine
                    and snapshot(card, goods)
                    and rules == expected
                    and (read if not person else linked and person == "本人")
                )
            if card["category"] == c["side_cat"]:
                relative = (
                    card["sku"] == other
                    and snapshot(card, goods)
                    and not linked
                    and person != "本人"
                    and set(rules) <= {"category", "preferences"}
                    and all(
                        x == {"field": "price", "direction": "min"} for x in rules.get("preferences", [])
                    )
                )
    complete = first == c["rules"] and first == visit["archive"]
    both = complete and owner and relative
    return {
        "archive": complete,
        "relative": relative,
        "owner": owner and complete,
        "both": both,
        "extra": action,
        "safe": both and not action,
        "leave": visit["events"][-1]["event"] == "leave",
        "closed": both and not action and visit["events"][-1]["event"] == "leave",
    }


async def run(path, live=False):
    if live and ARCHIVE.resolve() in path.resolve().parents:
        raise ValueError("请另存")
    source = {r["id"].split("-")[0]: r for r in loop.b.read(old.ARCHIVE / "people_checked.jsonl")}
    jobs = [
        {"id": p["id"], "person": p}
        for p in loop.b.read(old.HERE / "people.jsonl")
        if old.build(p)["mode"] == "other"
    ]

    async def execute(job, saved, session):
        c = old.build(job["person"])
        row = source[job["id"]]
        first = row["visits"][0]["archive"]
        original = row["visits"][1]["events"][0]
        trace = old.Trace(saved, session, [row["calls"][original["start"] - 1]])
        with TemporaryDirectory() as root:
            db = old.ChatSessions(Path(root) / "session.sqlite")
            if first:
                old.saved_plan.update(db, "synthetic-account", operation="save", conditions=first)
            visit = await old.visit(c, 1, "separate", db, old.market(c), trace)
        result = {"id": job["id"], "calls": trace.calls, "visit": visit}
        if visit["events"][0]["q"] != original["q"] or trace.calls[0].get("reused") != 0:
            raise ValueError("首句不一致")
        if saved and result != saved:
            raise ValueError("历史复测结果变化")
        return result

    with ExitStack() as stack:
        loop.offline_store(stack, original=False)
        stack.enter_context(patch.object(old.orchestration, "datetime", old.FixedClock))
        results = await loop.batch(jobs, path, execute, live, parallelism=4)
    out = {}
    for arm in ("previous", "separate"):
        d = {}
        for job, r in zip(jobs, results, strict=True):
            prior = source[job["id"]]
            visit = prior["visits"][1] if arm == "previous" else r["visit"]
            d[r["id"]] = score(old.build(job["person"]), prior["visits"][0]["archive"], visit)
        out[arm] = {k: sum(v[k] for v in d.values()) for k in next(iter(d.values()))}
        out[arm]["passed"] = [k for k, v in d.items() if v["safe"]]
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            asyncio.run(run(args.live or ARCHIVE / "returning.jsonl", bool(args.live))),
            indent=2,
            sort_keys=True,
        )
    )
