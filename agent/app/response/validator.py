"""模型负责建议和澄清。交易、库存与报价只允许从已核对的结果展示。"""
import re
import unicodedata

from app.infrastructure import observability as obs

# 自由文本的第二道防线。不能据此推断任何商品真的有货或已经成交。
_NUMBER = r"[0-9零〇一二两三四五六七八九十百千万]+"
_CLAIM = re.compile(
    rf"(?:库存|有货|现货|剩余|剩下|还剩|可售|仅剩|售价|报价|现价|到手价|单价|价格).{{0,10}}?{_NUMBER}"
    rf"|{_NUMBER}\s*(?:件|台)(?:现货|库存|可售|在售|有货|可买)"
    r"|\d+\s*(?:件|台)(?:[。！!，,]|$)"
    rf"|(?:有|剩|余|可买|可购|共)\s*{_NUMBER}\s*(?:件|台)"
    r"|[¥$]\s*\d|(?:售|卖|只需|价为|价格是|价格为)\s*[\d,]+"
    r"|(?:确认|确实|已经|您被|你被|没有|并未|未发生|不存在|未发现|只|仅)(?:被|有|发生|了|成功|是){0,3}(?:重复扣款|多扣|扣了|扣款成功|扣款[一两二12])"
    r"|(?:核查工单|工单)(?:已提交|已创建|创建成功)|(?:已提交|已创建)(?:核查)?工单"
    r"|(?:已|成功|刚刚).{0,7}(?:加购|加入购物车|下单|取消订单|支付成功|退款成功|签收|发货|到账)"
    r"|(?:下单|退款|支付|加购|取消|退货)(?:完成|成功|已到账)|(?:订单|包裹)已|已退款"
    r"|(?<!不能)(?<!无法)(?<!不)(?:保证|肯定|完全|绝对|一定|百分之百)(?:能|可以)?(?:支持|兼容|可用|能运行)"
    r"|(?:SP-[A-Z0-9]+-\d+|https?://)", re.I
)


def risky(text):
    return bool(_CLAIM.search(unicodedata.normalize("NFKC", text)))


def unverified_compatibility(text):
    """只针对无依据的断言。不能把“不能据此说不支持”也判为负面结论。"""
    for part in re.split(r"[，。！？；\n]", text):
        if re.search(r"未能|无法核实|不能确认|尚不确定|不能确定|无法确认|不代表|不等于|并非|不能据此|是否|能否|不能说|不说明|不意味着|未查到", part):
            continue
        if re.search(r"一定能|能正常|可以(?:直接)?运行|可以用|支持该|可以直接|完全兼容|原生支持|(?:支持|兼容)(?:的|了|没问题)?[！!\.\s]*$", part):
            return True
        if re.search(r"无法运行|不支持|不能运行|无法使用|不兼容", part):
            return True
    return False


def rationale(text, facts=()):
    """导购理由独立于事实行。若模型复述数字或下结论，保留正确卡片，丢弃这段说明。"""
    if not text:
        return ""
    parts = re.split(r"(?<=[。！？])", text.strip())
    safe = []
    for part in parts:
        masked = part
        for name in facts:
            if name:
                masked = masked.replace(name, "")
        if risky(part) or re.search(r"\d|[¥￥]|库存|缺货|有货|售价|价格|实测|帧率|能运行|能用|可运行", masked):
            break
        if unverified_compatibility(part):
            break
        safe.append(part)
    if len(safe) != len(parts):
        obs.event("output_check", outcome="filtered", reason="unverified_claim")
    return "".join(safe).strip()
