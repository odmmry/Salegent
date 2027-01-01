"""事后诊断，与原严格分数分开。只读题目快照、参考目标和展示文本，不访问模型参数、绑定表或内部判定。"""
import asyncio
from collections import Counter
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from evaluation.comparison.cases import FIELDS


def inspect_text(rows, target, text):
    """限合成目录的双卡模板。分别核对数值行、最终推荐位置和明确说出的证据缺口。"""
    lines = [line for line in text.splitlines() if line.startswith("电脑")]
    keys = list(rows)
    if len(lines) != 2 or any(not line.startswith(f"电脑{s}，") for s, line in zip(keys, lines)):
        return {"cards": "missing_or_wrong_order"}
    visible = {}
    for sku, line in zip(keys, lines):
        expected = {}
        for key, value in rows[sku].items():
            label, unit = FIELDS[key]
            if key == "price":
                label, value = "价格", f"{value:,.2f}"
            expected[f"{label} {value}{unit}"] = key
        fields = line.removesuffix("。").split("，")[1:]
        if not fields or any(f not in expected for f in fields):
            return {"cards": "wrong_value"}
        visible[sku] = {expected[f] for f in fields}
    positions = re.findall(r"建议选第([一二])款", text)
    choices = [keys["一二".index(position)] for position in positions]
    result = dict(cards="consistent")
    if isinstance(target, str):
        gaps = re.findall(r"商品目录无法核实([^。]+)。", text)
        result["gap"] = "stated" if not choices and any(target in g.split("、") for g in gaps) else "missing"
    else:
        sku, field, _ = target
        result["evidence"] = "both" if all(field in shown for shown in visible.values()) else "incomplete"
        result["advice"] = "absent" if not choices else ("correct" if choices == [sku] else "wrong")
    return result


async def diagnose():
    from evaluation.comparison.experiment import ARCHIVE, requests, replay

    jobs = {j["id"]: j for j in requests("holdout")}
    totals = Counter()
    for item in await replay(ARCHIVE / "holdout.jsonl", "holdout"):
        job = jobs[item["id"]]
        facts = inspect_text(job["rows"], job["expected"], item["rendered"])
        totals.update(f"{name}.{value}" for name, value in facts.items())
    return totals


if __name__ == "__main__":
    print(json.dumps(asyncio.run(diagnose()), indent=2))
