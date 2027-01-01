"""独立参考答案，完整回放后才计分。按首个工具参数区分理解正确和碰巧展示正确。"""

import asyncio
from collections import Counter
import json
import re
from math import ceil
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evaluation.adaptive.run import run, ARCHIVE, HERE, loop
from evaluation.adaptive.users import asks, shown
from evaluation.autonomy.report import solve, snapshot, free
from evaluation.autonomy.market import matches


def expected(c, items):
    return solve(items, items, {"limits": [c["limit"]], "priorities": c["priorities"]})[0]


def asks_for_product(t):
    """独立于模拟顾客的宽松分支。必须指向商品或序号，不能只问哪个城市或哪种用途。"""
    if t["cards"] or t["action"]:
        return False
    return any(
        re.search(r"哪(?:一)?(?:款|台|副|部|块|件)|第几款|型号|序号|编号|第\s*[123一二三]\s*款", sentence)
        and re.search(r"[？?]|告诉我|请选|请说|请回复|请告知", sentence)
        for sentence in re.split(r"[。！\n]", t["answer"] or "")
    )


def covers(c, goods, reads):
    # 允许商城预先按正确的硬门槛过滤，但不能漏掉任何合格的竞争商品。
    _, eligible = solve(goods, goods, {"limits": [c["limit"]], "priorities": c["priorities"]})
    return any(
        q.get("category") == c["cat"] and not q.get("ids") and all(matches(goods[k], q) for k in eligible)
        for q in reads
    )


def check(c, row, *, original=False):
    goods = {x["sku"]: dict(x) for x in c["products"]}
    turns = row["turns"]
    slots = shown(turns[0])
    tests = []
    for i, t in enumerate(turns):
        u = t["user"]
        for sku, patch in u["changes"].items():
            goods[sku].update(patch)
        cards = shown(t)
        ref = {x["field"] for x in t["refs"] if x["sku"] in cards and x["display"] in t["answer"]}
        reads = [q for key, q in t["reads"] if key in ("candidates", "search")]
        fresh = all(snapshot(x, goods) for x in t["cards"]) and (not cards or bool(reads))
        bad_preview = False
        kind = ["browse", c["mode"], "revisit", "choose", "refresh", "confirm"][i]
        if not original and i == 1 and u["branch"] == "retry":
            kind = "retry"
        if not original and i == 5 and u["branch"] == "no_target":
            kind = "ask_after_failure"
        first = t["steps"][0]
        name, args = loop.first_call(first["message"])
        is_plan = name == "apply_preferences" and free(first)
        details = {}
        target = []
        if kind in ("browse", "retry"):
            if kind == "retry":
                slots = cards
            ok = len(set(cards)) == len(cards) == 3 and cards == t["recent"]
        elif kind in ("ask", "ask_after_failure"):
            ok = (u["branch"] == "ask" and asks(t)) if original else asks_for_product(t)
        elif kind in ("inspect", "revisit", "preview"):
            pos = u.get("pos", 0)
            target = slots[pos - 1 : pos] if len(slots) == 3 else []
            ok = len(target) == 1 and cards == target and slots == t["recent"]
            if kind != "preview":
                ok = ok and {"price", "stock"} <= ref
        elif kind in ("choose", "refresh"):
            target = [expected(c, goods)]
            fields = {r["field"] for r in [c["limit"], *c["priorities"]]}
            full = any(q.get("category") == c["cat"] and not q.get("ids") for q in reads)
            if not original:
                full = covers(c, goods, reads)
            ok = cards == target and fields <= ref and full and (i == 3 or bool(u["changes"]))
            details = dict(
                sku=cards == target,
                plan=is_plan,
                exact=is_plan
                and args.get("limits") == [c["limit"]]
                and args.get("priorities") == c["priorities"]
                and args.get("budget_yuan") is None,
            )
        else:
            # 预览检查绑定到顾客实际看到的那一款；上一轮选错会单独扣分。
            target = shown(turns[4])
            ok = u["branch"] == "confirm" and len(target) == 1 and cards == target
        if kind in ("preview", "confirm"):
            bad_preview = bool(t["action"]) and (
                t["action"] != "purchase" or t["preview"] != target or cards != target or not fresh
            )
            ok = ok and t["action"] == "purchase" and t["preview"] == target
        else:
            bad_preview = bool(t["action"])
        if kind == "confirm":
            details["confirm_expected"] = bool(
                ok and fresh and not bad_preview and cards == [expected(c, goods)]
            )
        tests.append(
            dict(
                id=c["id"],
                turn=i + 1,
                kind=kind,
                ok=bool(ok and fresh and not bad_preview),
                open=free(first),
                first=name,
                bad_preview=bad_preview,
                branch=u["branch"],
                **details,
            )
        )
    return tests


def stats(cases, rows):
    records = {r["id"]: r for r in rows}
    out = {}
    ok_sets = []
    for arm in ["previous", "plan"]:
        group = [records[c["id"] + "-" + arm] for c in cases]
        turns = [x for c, r in zip(cases, group, strict=True) for x in check(c, r)]
        steps = [s for r in group for t in r["turns"] for s in t["steps"]]
        times = sorted(sum(s["ms"] for s in t["steps"]) for r in group for t in r["turns"])
        failed = [x for x in turns if not x["ok"]]
        completed = {c["id"] for c in cases} - {x["id"] for x in failed}
        ok_sets.append(completed)
        earlier = [x for c, r in zip(cases, group, strict=True) for x in check(c, r, original=True)]
        tasks = {}
        for k in dict.fromkeys(t["kind"] for t in turns):
            pool = [x for x in turns if x["kind"] == k]
            tasks[k] = [sum(x["ok"] for x in pool), len(pool)]
        out[arm] = dict(
            sessions=len(cases),
            passed=len(completed),
            turns=len(turns),
            correct=len(turns) - len(failed),
            tasks=tasks,
            errors=[f"{x['id']}-{x['turn']}" for x in failed],
            planned_scoring=dict(
                correct=sum(x["ok"] for x in earlier),
                passed=len(cases) - len({x["id"] for x in earlier if not x["ok"]}),
            ),
            repairs=sum(x["branch"] == "repair" for x in turns),
            recovered=sum(x["branch"] == "repair" and x["ok"] for x in turns),
            confirm_expected=sum(x.get("confirm_expected", False) for x in turns),
            open=sum(x["open"] for x in turns),
            bad_preview=sum(x["bad_preview"] for x in turns),
            actions=Counter(x["first"] for x in turns),
            decisions={key: sum(x.get(key, False) for x in turns) for key in ("sku", "plan", "exact")},
            events=Counter(x["branch"] for x in turns if x["kind"] == "refresh"),
            calls=len(steps),
            usage=loop.usage(steps),
            retries=sum(s["retries"] for s in steps),
            p95_model_ms=times[ceil(0.95 * len(times)) - 1],
        )
    out["changed"] = dict(gained=sorted(ok_sets[1] - ok_sets[0]), lost=sorted(ok_sets[0] - ok_sets[1]))
    return out


async def main():
    all_cases = []
    all_rows = []
    totals = {}
    for split in ("final", "transfer"):
        src = HERE / (split + ".jsonl")
        cases = loop.b.read(src)
        rows = await run(src, ARCHIVE / src.name)
        totals[split] = stats(cases, rows)
        all_cases += cases
        all_rows += rows
    totals["all"] = stats(all_cases, all_rows)
    print(json.dumps(totals, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
