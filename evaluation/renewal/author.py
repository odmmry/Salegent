"""Freeze the shop first. Independent requests generate goals, never a dialogue or an answer key."""

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evaluation.renewal.cases import TYPES, case, market
from evaluation.renewal.run import ACTOR, HERE, loop

THEMES = [
    "两个用途之间的取舍",
    "应急备用和主选的关系",
    "先查旧条件再判断要不要临时例外",
    "替不同人分配采购款",
    "给同一件商品设两种比较标准",
    "需求之间发生冲突，明确让步次序",
    "在替代品和原首选之间权衡",
    "先筛再针对入围者做额外核算",
]
TASK = """为中文商城助手设计一个有唯一可验证结果的陌生采购任务。你是出题人，看不到任何导购实现，给另一位自由扮演顾客的模型写一份生活目标。可参考主题自由设计，至少有两项相互依赖的要求或条件分支，两项都要实际有用。只允许使用所给品类和可见属性及价格。任务应要求提供商品卡和具体判断依据，条件要明确且可验证。允许按原存档做临时例外，也可独立选购。原存档的数值顾客记不清，引用时只说沿用上次的方案。禁止写商品名、品牌、正确结果、库存数据、逐轮台词、具体工具或程序信息。不要保存或发起交易。JSON 仅有 goal 字符串，不超过190字。"""


def source(i):
    c = case("intact", i)
    c.update(group="blind", id=f"blind{i + 1}", seed=f"unknown-{i}")
    cat = c["cat"]
    label, _, a, b = TYPES[cat]
    info = {
        "主题": THEMES[i],
        "品类": label,
        "属性": [x[:3] for x in [a, b]],
        "仅出题人可见的在售选项": [
            [x["price"], x["specs"]] for x in market(c).items.values() if x["category"] == cat
        ],
        "仅出题人可见的原方案": c["initial"],
    }
    body = {
        "model": ACTOR,
        "temperature": 0.9,
        "thinking": {"type": "disabled"},
        "max_tokens": 520,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": TASK}, {"role": "user", "content": loop.b.dump(info)}],
    }
    return c, body


async def generate(path, live=False):
    async def request(job, old, session):
        c, body = source(job["i"])
        record = old or {"id": job["id"], "input": loop.api.digest(body), **await loop.query(session, body)}
        if record["input"] != loop.api.digest(body):
            raise ValueError("出题输入改变")
        c["goal"] = json.loads(record["message"]["content"])["goal"]
        if not c["goal"].strip():
            raise ValueError("空目标")
        return record

    records = await loop.batch(
        [{"id": "design" + str(i), "i": i} for i in range(8)],
        path / "design.jsonl",
        request,
        live,
        parallelism=4,
    )
    cases = []
    for i, row in enumerate(records):
        c, _ = source(i)
        c["goal"] = json.loads(row["message"]["content"])["goal"]
        cases.append(c)
    if live:
        with (path / "blind.jsonl").open("x") as f:
            f.write("".join(loop.b.dump(c) + "\n" for c in cases))
    elif cases != loop.b.read(HERE / "blind.jsonl"):
        raise ValueError("题目和首次生成结果不符")
    return len(cases)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--draft", type=Path)
    a = p.parse_args()
    if a.draft and (HERE.resolve() in a.draft.resolve().parents or a.draft.resolve() == HERE.resolve()):
        p.error("请另存草稿")
    print(asyncio.run(generate(a.draft or HERE, bool(a.draft))))
