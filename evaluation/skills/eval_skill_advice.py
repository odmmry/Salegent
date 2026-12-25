"""单独复测顾客需要选择建议时的呈现效果。保持主实验的四组结果不变。"""
import argparse
import asyncio
from unittest.mock import patch

from eval_skills import CASES, run


async def followup():
    first, original = CASES["ambiguous"]
    for question in (original,
                     "我没说要买，能讲讲什么情况下该选哪台吗？",
                     "平时用的工作软件只提供 Windows 版。这两台之间怎么选？先不要下单。"):
        with patch.dict(CASES, ambiguous=[first, question]):
            await run("ambiguous", "static")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True, help="将产生模型 API 费用")
    parser.parse_args()
    asyncio.run(followup())
