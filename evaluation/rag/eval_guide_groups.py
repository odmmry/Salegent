"""按原问题走购物助手实际工具循环。默认复核已存脱敏结果，仅 --live 请求模型。"""
import argparse
import asyncio
from collections import Counter
from contextvars import ContextVar
from functools import partial
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))
ARCHIVE = ROOT / "docs/experiments/guide-groups"
DATA = ROOT / "samples/software-guides-v1"


def cases():
    # 旧版要求全答或全拒。明确两道题允许并要求返回有依据的部分，保留原始标注不变。
    allowed = {"extra_08": ["inv_storage"], "extra_12": ["rvt_ram"]}
    for line in (ARCHIVE.parent / "guide-selection/rows.jsonl").read_text().splitlines():
        r = json.loads(line)
        yield r["id"], r["question"], allowed.get(r["id"], r["gold"]), r["id"] in allowed
    yield from json.loads((DATA / "group_cases.json").read_text())


def score(rows, selected=None):
    expected = list(cases()) if selected is None else selected
    by_id = {r["id"]: r for r in rows}
    assert len(rows) == len(by_id) == len(expected)
    totals, passed, mismatch = Counter(), Counter(), {}
    for key, question, gold, partial_needed in expected:
        row = by_id[key]
        assert row["question"] == question
        kind = "partial" if partial_needed else "answered" if gold else "clarify"
        totals[kind] += 1
        if set(row["actual"]) == set(gold) and row["reason"] == kind:
            passed[kind] += 1
        else:
            mismatch[key] = dict(expected=gold, actual=row["actual"], reason=row["reason"])
    return dict(count=len(rows), totals=dict(totals), passed=dict(passed), mismatch=mismatch,
                groups=sum(r["groups"]>1 for r in rows), retried=sum(r["retried"] for r in rows),
                model_calls=sum(r["calls"] for r in rows), max_reads=max(r["reads"] for r in rows))


def selected_cases(args):
    catalog = list(cases())
    if not args.live:
        if args.ids or args.all or args.max_calls is not None:
            raise ValueError("离线复核无需范围或调用额度")
        return catalog
    if not (args.ids or args.all) or not args.max_calls or args.max_calls < 1:
        raise ValueError("真实模型会产生费用，必须指定 --ids 题号列表 或 --all，并设置 --max-calls 正整数")
    if args.all:
        return catalog
    keys = args.ids.split(",")
    bank = {c[0]: c for c in catalog}
    if len(set(keys)) != len(keys) or any(k not in bank for k in keys):
        raise ValueError("题号未知或重复，请使用英文逗号分隔")
    return [bank[k] for k in keys]


class RequestLimit:
    """按实际向模型发起的请求计数。共享同一事件循环，检查和扣减之间没有 await。"""
    def __init__(self, limit):
        self.remaining = limit

    async def invoke(self, create, data, **request):
        from app.memory.compression import BudgetExceeded
        if self.remaining <= 0:
            data["blocked"] = True
            raise BudgetExceeded
        self.remaining -= 1
        data["attempts"] += 1
        result = await create(**request)
        if result.usage is not None:
            data["reported"] += 1
            data["input_tokens"] += result.usage.prompt_tokens
            data["output_tokens"] += result.usage.completion_tokens
        return result


async def live(out, selected, limit):
    import httpx
    from app.knowledge import client
    from app.knowledge.main import app
    from app.api.chat import ask_model
    from app.memory.compression import TurnBudget
    from app.tools.catalog import Shopping
    from app.tools.orders import OrderTools
    from app.infrastructure import observability as obs

    gate = asyncio.Semaphore(4)
    stats = ContextVar("stats", default=None)

    remaining = RequestLimit(limit)
    original = TurnBudget.invoke

    async def bounded(turn, create, **request):
        # 在商城单轮预算内部扣减整批额度，连接失败的重试也必须经过此处。
        return await original(turn, partial(remaining.invoke, create, stats.get()), **request)

    def record(event, *args, **fields):
        info = stats.get()
        if info is not None and event == "guide_batch":
            info["groups"] = max(info["groups"], fields["groups"])
            info["retried"] |= fields["retry"]
            info["reads"] = fields["reads"]

    async def run(key, question, *_):
        async with gate:
            if not remaining.remaining:
                return None
            data = dict(id=key, question=question, groups=0, retried=False, reads=0,
                        attempts=0, blocked=False, reported=0, input_tokens=0, output_tokens=0)
            stats.set(data)
            result = await ask_model(question, OrderTools(None), shopping=Shopping(None,False,None,[]))
            data.update(reason=result["stop_reason"], answer=result["answer"], tools=result["tools"],
                        calls=result["model_calls"], actual=[x["id"] for x in result.get("evidence",[])])
            with (out/"running.jsonl").open("a") as file:
                print(json.dumps(data,ensure_ascii=False),file=file)
            return data

    local = partial(client.search, transport=httpx.ASGITransport(app=app))
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, SALEGENT_GUIDE_DB=str(Path(tmp)/"test.db")), \
            patch.object(client, "search", local), patch.object(obs, "event", record), patch.object(TurnBudget, "invoke", bounded):
        rows = await asyncio.gather(*(run(*item) for item in selected))
        return [row for row in rows if row is not None]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live",action="store_true")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--ids", help="仅重测指定题，如 extra_08,extra_12")
    scope.add_argument("--all", action="store_true", help="显式选择整批题")
    parser.add_argument("--max-calls", type=int, help="整批真实模型请求硬上限，含重试")
    parser.add_argument("--out",type=Path,default=ROOT/".tools/guide-groups/eval")
    args = parser.parse_args()
    try:
        selected = selected_cases(args)
    except ValueError as exc:
        parser.error(str(exc))
    if args.live:
        args.out.mkdir(parents=True,exist_ok=True)
        (args.out/"running.jsonl").write_text("")
        entries = asyncio.run(live(args.out, selected, args.max_calls))
        (args.out/"rows.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False)+"\n" for r in entries))
        done = [r for r in entries if not r["blocked"]]
        completed = {r["id"] for r in done}
        metrics = score(done, [c for c in selected if c[0] in completed]) if done else {"count": 0}
        report = dict(model=os.environ["OPENAI_MODEL_ID"], **metrics,
                      incomplete=[c[0] for c in selected if c[0] not in completed],
                      usage={k:sum(r[k] for r in entries) for k in ("attempts","reported","input_tokens","output_tokens")})
        (args.out/"metrics.json").write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n")
        print(report)
        if report["incomplete"]:
            sys.exit("已达调用上限，未完成的题目不参与评分")
    else:
        entries = [json.loads(s) for s in (ARCHIVE/"rows.jsonl").read_text().splitlines()]
        report = json.loads((ARCHIVE/"metrics.json").read_text())
        assert report == dict(model=report["model"], **score(entries))
        print(score(entries))
