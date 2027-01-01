"""明确索取只读确认卡与否决实际写入可以同时成立。"""

import re


def preview_only(text):
    # 仅识别单独否决写入的尾句。否决或撤回预览、仅核价、回顾过去的请求均不得放开。
    parts = re.split(r"[，,。；;！!？?\n]+", text.strip().rstrip("。！!；;"))
    if len(parts) < 2 or not re.fullmatch(
        r"\s*(?:先|暂时)?(?:不要|别|不用|不)(?:帮我|真的?|直接|实际)?(?:加入?购物车|加购|下单|结算)\s*",
        parts[-1],
    ):
        return False
    before = "，".join(parts[:-1])
    if re.search(r"别|不|无需|取消|算了|撤回|刚才|之前|刚刚|原本|本想|只查|只看价格", before):
        return False
    return bool(
        re.search(
            r"(?:只出|出一张|给我|请|展示|生成|帮我|先看|先核实|只看|想看|发我|看看|看一下)"
            r"[^，]{0,42}(?:确认卡|加购预览|购买预览|生成预览)|生成预览(?:即可|就好)?$",
            before,
        )
    )


def copied_context(text):
    return bool(re.search(r"(?:展示顺序|待用户确认的加购预览)\s*\[\s*\{", text))
