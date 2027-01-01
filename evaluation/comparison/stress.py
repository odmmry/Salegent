"""冻结已正确的结构化建议，只改变一处卡片事实或展示顺序。全程离线。"""
import asyncio
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from evaluation.comparison.experiment import ARCHIVE, Selection, load, replay, requests, setup_shop
from app.runtime.tool_result import Stop


async def challenge(job, raw, change):
    rows, args = deepcopy(job["rows"]), deepcopy(raw)
    choice = args["comparison"]
    sku, key = choice["sku"], choice["field"]
    other = next(s for s in rows if s != sku)
    expected = None
    if change == "original":
        expected = sku
    elif change == "reorder":
        args["skus"].reverse()
        expected = sku
    elif change == "reverse":
        rows[sku][key], rows[other][key] = rows[other][key], rows[sku][key]
    elif change == "tie":
        rows[sku][key] = rows[other][key]
    elif change == "wrong_sku":
        choice["sku"] = other
    else:
        raise ValueError(change)
    shop = setup_shop(rows)
    result = await shop.select(Selection.model_validate(args))
    if not isinstance(result, Stop) or result.reason != "answered" or shop.action:
        return False
    # 不能用“拒绝展示所有结果”通过。独立核对可见行、卡片顺序和记忆指向。
    if [c["sku"] for c in shop.cards] != args["skus"] or shop.context.recent != args["skus"]:
        return False
    for s in rows:
        if not any(line.startswith("电脑"+s+"，") for line in result.answer.splitlines()):
            return False
    refs = [c["sku"] for c in shop.context.cards if c.get("recommended_at_display")]
    if expected is None:
        return not refs and "建议选" not in result.answer
    marker = ("建议选第一款", "建议选第二款")[args["skus"].index(expected)]
    return refs == [expected] and marker in result.answer and result.answer.count("建议选") == 1


async def evaluate():
    path = ARCHIVE / "holdout.jsonl"
    data = load(path, "holdout")
    jobs = {j["id"]: j for j in requests("holdout")}
    changes = ("original", "reorder", "reverse", "tie", "wrong_sku")
    hits, failed, eligible = Counter(), [], []
    for scored in await replay(path, "holdout"):
        name = scored["id"]
        args = data[name]["args"]
        if not scored["final"] or not args.get("comparison"):
            continue
        eligible.append(name)
        for change in changes:
            ok = await challenge(jobs[name], args, change)
            hits[change] += int(ok)
            if not ok:
                failed.append((name, change))
    return dict(eligible=len(eligible), passed=dict(hits), failures=failed)


if __name__ == "__main__":
    report = asyncio.run(evaluate())
    print(json.dumps(report, indent=2))
    if report["failures"] or not report["eligible"]:
        raise SystemExit(1)
