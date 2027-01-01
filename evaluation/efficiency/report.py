"""不读模型密钥。重放单步及多轮归档，校验请求并按统一空闲时段单价估算费用。"""

import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evaluation.efficiency import dialogue, production, transfer
from evaluation.efficiency.cost import ARCHIVE


def estimate(usage):
    # 人民币 / 百万 Token。缓存命中、未命中、输出分别为 0.02、1、4。
    hit = usage["prompt_cache_hit_tokens"]
    prompt = usage["prompt_tokens"]
    if not 0 <= hit <= prompt:
        raise ValueError("缓存命中量越界")
    return round((hit * 0.02 + prompt - hit + 4 * usage["completion_tokens"]) / 1e6, 8)


def comparison(groups):
    for row in groups.values():
        row["estimated_cny"] = estimate(row["usage"])
    return {
        arm: dict(
            **row,
            token_saving_pct=round(
                100 * (1 - row["usage"]["total_tokens"] / groups["full"]["usage"]["total_tokens"]), 2
            ),
            cost_saving_pct=round(100 * (1 - row["estimated_cny"] / groups["full"]["estimated_cny"]), 2),
        )
        for arm, row in groups.items()
    }


def pooled(a, b):
    """同一题集重复两次，保留独立样本分母。"""
    return comparison(
        {
            arm: dict(
                usage={k: x["usage"][k] + b[arm]["usage"][k] for k in x["usage"]},
                **{
                    k: x[k] + b[arm][k]
                    for k in (
                        "calls",
                        "first",
                        "first_reason",
                        "first_with_rules",
                        "visible",
                        "strict",
                        "strict_dialogues",
                        "wrong",
                        "actions",
                    )
                },
            )
            for arm, x in a.items()
        }
    )


async def main():
    single = {}
    for split in ("original", "replica"):
        single[split] = await production.run(split, ARCHIVE / (split + ".paired.jsonl"))
    single["pilot"] = await transfer.run(ARCHIVE / "transfer.jsonl")
    for split in ("B", "reserve", "combo", "boundaries", "transfer"):
        single[split] = await production.historical(split)
    sessions = {}
    for split in ("dev", "final", "retest", "confirm", "repeat", "liveprice", "repair", "pricecheck"):
        rows = await dialogue.run(split, ARCHIVE / (split + ".turns.jsonl"))
        if split == "confirm":
            rows.update(await dialogue.run(split, ARCHIVE / "confirm.route.jsonl", arms=("route",)))
        sessions[split] = comparison(rows)
    sessions["same_eight_twice"] = pooled(sessions["confirm"], sessions["repeat"])
    return dict(single=single, dialogues=sessions)


if __name__ == "__main__":
    print(json.dumps(asyncio.run(main()), ensure_ascii=False, indent=2))
