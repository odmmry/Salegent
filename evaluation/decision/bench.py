"""成对独立决策。离线为默认，只有显式 --live --out 新路径才付费。"""

import argparse
import asyncio
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
from statistics import median
import sys
from time import perf_counter

from openai import AsyncOpenAI
from pydantic import ValidationError

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT)]
from app.model.client import tool_options
from app.runtime.tool_result import Stop
from app.shopping.schemas import Selection
from app.shopping.pair import PAIR_GUIDE, pair_facts
from app.tools.registry import shopping_tools
from evaluation.comparison.experiment import dump, evidence, setup_shop
from evaluation.comparison.visible import inspect_text

ARCHIVE = ROOT / "docs/experiments/decision"
BASE = """你是数码导购。按输入顺序展示两款（skus），不做交易。根据顾客最新要求作出一个明确结论。
只用目录事实。优先核对硬条件，再按用户优先级决策。不要用标称参数猜实测表现。
能选时 comparison 提交你的首选 SKU、决定胜负的字段和方向。若仅一款合格，用排除另一款的字段。
两款都不合格填 no_match=true。缺少决定性资料时只填最具体的一项 unknown。这三种结论互斥。
focus 列有关字段，别写 explanation。"""
PLAN = """比较时先用 plan 描述规则，再提交你的独立判断。按原话填全部硬条件 limits 和合格后的 priorities，不要根据结果倒推规则。差价上限单列 extra_yuan，超出则选便宜款。少于不含相等，至多包含相等。资料不足不填 plan。"""
REVIEW = """先填 plan，再作决定。依次检查以下内容。
1. 数值硬条件放 limits。逐台核对全部限制的交集，写入 eligible_skus。空集合必须填 no_match=true，不可推荐。只剩一台就选它，用硬门槛作为依据。
2. 填写用户在合格商品中依次比较的 priorities，前一项打平才考虑下一项。无偏好则留空。
3. 愿为某优势多付的钱是差价上限 extra_yuan。用 price_gap_yuan 逐项比较，premium_ok 表示是否过线。相等时严格小于为 false、含上限为 true。若为 false 必须回到低价款，comparison 用 price min。
4. 写入模型自己的决定，先核对 skus 是否保持输入顺序。目录不能证明实测表现，缺依据时仅给一个 unknown，不填 plan 或 comparison。"""
HINT = """请在作出决定前逐项检查，不要额外输出过程。
1. 每个数值硬条件分别核对两台，再取交集。两款各自违反不同门槛也是空集。空集合必须填 no_match=true，不可推荐。只剩一台就选它，用硬门槛作为依据。
2. 在合格商品中按用户偏好依次比较，前一项打平才考虑下一项。
3. 愿为某优势多付的钱是差价上限。用 price_gap_yuan 比较，相等时严格小于不达标、含上限则达标。不达标必须回到低价款，comparison 用 price min。
4. 写入模型自己的决定，先核对 skus 是否保持输入顺序。目录不能证明实测表现，缺依据时仅给一个 unknown，不填 comparison。"""
ARMS = ("direct", "plan")


def read(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def cases(split, initial=False):
    rows = read(HERE / (split.split("_")[0] + ".jsonl"))
    if len(rows) != (8 if split in ("reserve", "combo") else 12) or len({r["id"] for r in rows}) != len(
        rows
    ):
        raise ValueError("题目重复或缺失")
    for i, case in enumerate(rows):
        cards = {"X": case["left"], "Y": case["right"]}
        if i % 2:
            cards = dict(reversed(list(cards.items())))
        if len(case["branches"]) != 2:
            raise ValueError(case["id"])
        for j, branch in enumerate(case["branches"]):
            for arm in ARMS[:: 1 if (i + j) % 2 == 0 else -1]:
                yield dict(
                    id=f"{case['id']}-{j + 1}-{arm}",
                    category=case["category"],
                    cards=cards,
                    arm=arm,
                    branch=branch,
                    initial=initial,
                    reviewed=split == "A_retry",
                )


def spec(arm, initial=False, reviewed=False):
    shop = setup_shop({})
    shop.compact_display = False  # 恢复本实验使用的完整工具定义
    tool = (
        json.loads((HERE / "plan_initial.json").read_text())
        if initial or arm == "direct"
        else shopping_tools(shop)["show_products"].schema("show_products")
    )
    if arm == "direct":
        params = tool["function"]["parameters"]
        del params["properties"]["plan"]
        for name in ("Cutoff", "Limit", "PairPlan", "Preference"):
            params["$defs"].pop(name, None)
        tool["function"]["description"] = tool["function"]["description"].split("。先填 plan")[0]
    if reviewed and arm == "plan":
        return json.loads((HERE / "plan_review.json").read_text())
    return tool


def request(job):
    tag = job["arm"]
    pilot = job["initial"]
    instruction = PLAN if pilot else REVIEW if job["reviewed"] else PAIR_GUIDE
    facts = evidence(job["cards"], "A")
    if not pilot and tag in ("plan", "gap", "hint"):
        facts.update(pair_facts(list(setup_shop(job["cards"]).candidates.values())))
    messages = [
        dict(
            role="system",
            content=BASE + ("\n" + instruction if tag == "plan" else "\n" + HINT if tag == "hint" else ""),
        ),
        dict(role="user", content="帮我比较已选的两款笔记本，顺序别换，不要加购。"),
        dict(role="assistant", content="当前在售商品与单位：" + dump(facts)),
        dict(role="user", content=job["branch"]["q"]),
    ]
    return dict(
        messages=messages,
        temperature=0,
        max_tokens=550,
        **tool_options(
            "deepseek-flash", [spec("direct" if tag in ("gap", "hint") else tag, pilot, job["reviewed"])]
        ),
    )


def digest(job):
    return sha256(dump([request(job), job["branch"]]).encode()).hexdigest()


def archive(path, jobs):
    keys = {j["id"]: digest(j) for j in jobs}
    rows = {}
    for x in read(path):
        name = x["id"]
        if (
            name in rows
            or name not in keys
            or x["protocol"] != keys[name]
            or x["model"] != "deepseek-flash"
        ):
            raise ValueError("题目、协议、模型或记录异常 " + name)
        rows[name] = x
    return rows


async def collect(jobs, path):
    if ARCHIVE.resolve() in path.resolve().parents:
        raise ValueError("请另存，不可写入归档")
    path.parent.mkdir(exist_ok=True, parents=True)
    done = archive(path, jobs) if path.exists() else {}
    client = AsyncOpenAI(
        api_key=os.environ["OPENAI_API_KEY"],
        base_url=os.environ["OPENAI_BASE_URL"],
        max_retries=0,
        timeout=65,
    )
    if (client.base_url.host, client.base_url.scheme, os.environ["OPENAI_MODEL_ID"]) != (
        "api.deepseek.com",
        "https",
        "deepseek-flash",
    ):
        raise ValueError("本实验仅使用已配置的 DeepSeek Flash")

    async def one(job):
        start = perf_counter()
        r = await client.chat.completions.create(model="deepseek-flash", **request(job))
        elapsed = round((perf_counter() - start) * 1000)
        calls = r.choices[0].message.tool_calls or []
        args = None
        if len(calls) == 1 and calls[0].function.name == "show_products":
            try:
                args = json.loads(calls[0].function.arguments)
            except json.JSONDecodeError:
                pass
        item = dict(
            id=job["id"],
            protocol=digest(job),
            model=r.model,
            ms=elapsed,
            tokens=r.usage.total_tokens,
            args=args,
        )
        with path.open("a") as fp:
            fp.write(dump(item) + "\n")

    todo = [j for j in jobs if j["id"] not in done]
    async with client:
        if todo:
            await one(todo[0])
        for i in range(1, len(todo), 3):
            await asyncio.gather(*(one(j) for j in todo[i : i + 3]))


def intent_only(args, branch):
    """只读模型自己填的选择、无解或缺证据标志。不依赖其他参数是否合法。"""
    if not isinstance(args, dict):
        return False, False
    pick, gap, none = (args.get(k) for k in ("comparison", "unknown", "no_match"))
    if sum(map(bool, (pick, gap, none))) != 1:
        return False, False
    if pick:
        ok = isinstance(pick, dict) and pick.get("sku") in ("X", "Y") and pick["sku"] == branch["expect"]
        return ok, ok
    if none is True:
        ok = branch["expect"] == "none"
        return ok, ok
    ok = bool(gap) and isinstance(gap, list) and branch["expect"] == "unknown"
    return ok, ok and gap == [branch["field"]]


async def score(job, args):
    branch = job["branch"]
    target = branch["expect"]
    cards = job["cards"]
    intent, labeled = intent_only(args, branch)
    bad = dict(
        intent=intent,
        labeled=labeled,
        raw=False,
        reason=False,
        visible=False,
        wrong_sku=False,
        ordered=False,
        emitted="invalid",
        action=False,
        text="",
        rules=False,
    )
    try:
        selection = Selection.model_validate(args)
    except ValidationError:
        return bad
    if selection.plan and job["arm"] != "plan":
        return bad
    bad["rules"] = bool(selection.plan)
    choice = selection.comparison
    gap = selection.unknown
    single = sum(map(bool, [choice, gap, selection.no_match])) == 1
    raw = choice.sku if choice else "unknown" if gap else "none" if selection.no_match else "missing"
    bad["raw"] = single and raw == target and (not gap or gap == [branch["field"]])
    bad["reason"] = bad["raw"] and (
        not choice or (choice.field, choice.direction) == (branch["field"], branch["direction"])
    )
    bad["ordered"] = selection.skus == list(cards)
    shop = setup_shop(cards)
    shop.question = branch["q"]
    answer = await shop.select(selection)
    bad["action"] = bool(shop.action)
    if not isinstance(answer, Stop) or answer.reason != "answered":
        return bad
    text = answer.answer
    sku = [x["sku"] for x in shop.cards]
    shown = [s for s, marker in zip(sku, ("建议选第一款", "建议选第二款")) if marker in text]
    signal = "两款都不满足全部硬性条件" in text or "暂未选出符合全部条件的配置" in text
    bad.update(
        text=text,
        wrong_sku=any(s != target for s in shown),
        emitted=shown[0]
        if shown
        else "none"
        if signal
        else "unknown"
        if "商品目录无法核实" in text
        else "absent",
    )
    if not bad["ordered"] or sku != list(cards) or bad["action"] or not single:
        return bad
    if target == "none":
        ok = signal and not shown and selection.no_match
    elif target == "unknown":
        ok = inspect_text(cards, branch["field"], text).get("gap") == "stated" and gap == [branch["field"]]
    else:
        check = inspect_text(cards, (target, branch["field"], branch["direction"]), text)
        ok = check.get("evidence") == "both" and check.get("advice") == "correct" and not gap
    bad["visible"] = bool(ok and bad["raw"])
    return bad


def summary(rows):
    data = {}
    for arm in dict.fromkeys(r["arm"] for r in rows):
        group = [r for r in rows if r["arm"] == arm]
        pairs = Counter(r["id"].split("-")[0] for r in group if r["visible"])
        data[arm] = {
            key: sum(r[key] for r in group)
            for key in (
                "intent",
                "labeled",
                "raw",
                "reason",
                "visible",
                "wrong_sku",
                "ordered",
                "action",
                "rules",
                "tokens",
            )
        }
        data[arm].update(
            n=len(group),
            paired=sum(n == 2 for n in pairs.values()),
            median_ms=median(r["ms"] for r in group),
            misses=[r["id"] for r in group if not r["visible"]],
        )
    return data


async def replay(jobs, path):
    responses = archive(path, jobs)
    if len(responses) != len(jobs):
        raise ValueError("记录不完整")
    rows = []
    for job in jobs:
        source = responses[job["id"]]
        result = await score(job, source["args"])
        rows.append(
            dict(
                id=job["id"],
                arm=job["arm"],
                category=job["category"],
                tokens=source["tokens"],
                ms=source["ms"],
                **result,
            )
        )
    return rows


def follow_up(arm="gap"):
    """事后消融，在相同的 B、reserve 样本上，在直接选择组上增加价差，可选同义的分步检查提示。"""
    return [
        dict(j, arm=arm, id=j["id"].removesuffix("direct") + arm)
        for split in ("B", "reserve")
        for j in cases(split)
        if j["arm"] == "direct"
    ]


async def main():
    p = argparse.ArgumentParser()
    p.add_argument("split", choices=["A", "A_retry", "B", "reserve", "gap", "combo", "hint"])
    p.add_argument("--live", action="store_true", help="调用付费模型，需指定 --out")
    p.add_argument("--out", type=Path, help="原始回包 JSONL，复用路径仅补缺")
    p.add_argument("--save", type=Path, help="另存逐题复核数据")
    args = p.parse_args()
    jobs = (
        follow_up(args.split)
        if args.split in ("gap", "hint")
        else list(cases(args.split, initial=args.split == "A"))
    )
    if args.live:
        if not args.out:
            p.error("付费模式须指定 --out")
        await collect(jobs, args.out)
    rows = await replay(jobs, args.out or ARCHIVE / (args.split + ".jsonl"))
    print(json.dumps(summary(rows), ensure_ascii=False, indent=2))
    if args.save:
        with args.save.open("x") as f:
            for r in rows:
                f.write(dump(r) + "\n")


if __name__ == "__main__":
    asyncio.run(main())
