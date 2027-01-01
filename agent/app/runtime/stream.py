"""把本轮可公开的进度和经过检查的自然语言送给订阅者，不转发原始模型流。"""
import asyncio
from contextvars import ContextVar
from time import perf_counter
import re
import unicodedata

from app.infrastructure import observability as obs
from app.response.validator import risky, unverified_compatibility

current = ContextVar("stream_run", default=None)
preview_check = ContextVar("preview_check", default=None)

_LABELS = {
    "catalog": "正在筛选在售商品", "show_products": "正在核对商品配置",
    "get_product_schema": "正在读取品类和规格", "update_needs": "正在更新选购条件",
    "prepare_purchase": "正在核对购买信息", "search_guide": "正在查阅技术资料",
    "check_software": "正在核对软件兼容性", "search_support": "正在查阅售后政策",
    "cite_guide": "正在核对引用依据", "research": "正在核对资料来源",
    "list_my_orders": "正在查找订单", "find_purchases": "正在查找购买记录",
    "get_fulfillment": "正在查询物流", "inspect_order": "正在核对订单详情",
    "retry_order_checks": "正在补查未完成项", "review_cancel": "正在核对取消条件",
    "check_refund": "正在核对售后资格", "list_payment_records": "正在查阅支付记录",
    "query_payment_status": "正在核对支付状态", "recall": "正在回看本次对话",
    "recommend_saved": "正在按保存条件复核在售商品",
    "selection_memory": "正在核对选购方案", "request_login": "正在检查登录要求",
    "load_skill": "正在读取处理指南", "service": "正在查询服务信息",
}


PREVIEW_LIMIT = 1200
SENTENCE_ENDS = "。！？!?\n"


class LiveTurn:
    def __init__(self, journal, started, notify):
        self.notify = notify
        self.previews = 0
        self.journal = journal
        self.started = started
        self.reported = set()
        self.draft = ""

    def timing(self, stage):
        if stage not in self.reported:
            self.reported.add(stage)
            elapsed = perf_counter() - self.started
            obs.stream_latency.labels(stage).observe(elapsed)
            obs.event("stream_latency", stage=stage, elapsed_ms=round(elapsed * 1000, 2))

    async def publish(self, kind, **fields):
        if not await asyncio.to_thread(self.journal.append, dict(type=kind, **fields)):
            raise asyncio.CancelledError
        self.notify()
        self.timing("feedback")
        if kind == "preview":
            self.timing("text")

    async def clear(self):
        if self.draft:
            self.draft = ""
            await self.publish("reset")

    async def preview(self, text):
        # 只显示已经结束的整句，不放出半个数字、工具参数或待补正的业务结论。
        validate = preview_check.get()
        if not validate or len(text) > PREVIEW_LIMIT or self.previews >= 24:
            return
        end = max(text.rfind(ch) for ch in SENTENCE_ENDS) + 1
        sentence = text[:end].strip()
        if not sentence or len(sentence) <= len(self.draft) or sentence == "DONE":
            return
        normalized = unicodedata.normalize("NFKC", sentence)
        if (risky(normalized) or unverified_compatibility(normalized)
                or re.search(r"[\d¥$<>\[\]{}]|价格|售价|报价|库存|现货|有货|缺货|元|付款|订单|物流|发货|退款|支付|加购|扣款|到账|兼容|签收|https?:", normalized)
                or validate(sentence)):
            return
        self.previews += 1
        self.draft = sentence
        await self.publish("preview", text=sentence)


async def tool_progress(name):
    if run := current.get():
        await run.clear()
        await run.publish("progress", label=_LABELS.get(name, "正在核对相关信息"))


async def candidates(count):
    if run := current.get():
        await run.publish("progress", label=f"正在比较 {count} 个候选配置" if count > 1 else "正在核对候选配置")
