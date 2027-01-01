"""首批压缩消融。保留失败版本的提示与金额关系，只供实验重放。"""

from decimal import Decimal
from app.shopping.display_protocol import SIMPLE
import re

_MONEY = re.compile(r"(?<![0-9.,])([0-9]{1,7}(?:\.[0-9]{1,2})?)\s*(?:元|块)")


def comparisons(question, gap, premium=True):
    """只比较显式金额，不推断预算、是否接受或胜者。"""
    if not premium or gap is None:
        return {}
    numbers = list(dict.fromkeys(Decimal(n) for n in _MONEY.findall(question)))[:4]
    if not numbers:
        return {}
    delta = Decimal(str(gap))
    return {
        "差价与提及金额的数值关系": [
            f"{delta:g} {'<' if delta < n else '>' if delta > n else '='} {n:g}" for n in numbers
        ]
    }


GUIDE = """先填 plan，再作决定。
1. 只将用户明确的数值硬门槛放 limits，偏好不能编门槛。分别判定每个 matched，再取交集 eligible_skus。空集必须 no_match=true，不能推荐。唯一合格用排除另一款的硬条件为依据。
2. 合格后按 priorities 依次比较，平局才看下一项。
3. 比较 price_gap_yuan 与愿意多花的上限 extra_yuan。相等时 lt 不通过，lte 通过。premium_ok=false 必须选择便宜款，依据 price min。
4. skus 保持原序。comparison、no_match=true、unknown 三选一。缺实测依据仅填一个 unknown，不填 plan 与 comparison。"""


def has_price_context(question, history):
    # 模糊场景保留补差工具。当前轮可能只说“改成严格小于”。
    recent = [x["content"] for x in history if x["role"] == "user"]
    return bool(
        re.search(
            r"加钱|贵|价差|差价|补差|多花|多付|溢价|加价|多掏|多出|多给|多收|差额|多加|补[的贴款]|多[交支买掏花]|加.{0,6}[元块]|差.{0,6}[元块]|额外|再付|再出|价钱相差|价格相差|价格差距",
            " ".join([*recent, question]),
        )
    )


def guidance(shop):
    return GUIDE if has_price_context(shop.question, shop.context.history) else SIMPLE
