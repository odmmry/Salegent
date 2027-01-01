"""会话状态。续接码绑定游客或已验证账号，历史仅供理解指代。"""
from collections import OrderedDict
from app.memory.legacy_selection import upgrade
from copy import deepcopy
from dataclasses import dataclass, field
import json
from hashlib import sha256
from secrets import token_urlsafe
from time import monotonic


@dataclass
class OrderContext:
    order_id: str | None = None
    pending: bool = False


@dataclass
class ChatContext(OrderContext):
    pending_reads: dict = field(default_factory=dict)
    offer: dict = field(default_factory=dict)
    adjustments: dict = field(default_factory=dict)
    excluded_skus: list[str] = field(default_factory=list)
    last_event: dict = field(default_factory=dict)
    summary: str = ""
    requirements: dict = field(default_factory=dict)
    cards: list[dict] = field(default_factory=list)
    inspected: list[dict] = field(default_factory=list)
    guide: dict = field(default_factory=dict)
    history: list[dict] = field(default_factory=list)
    recent: list[str] = field(default_factory=list)
    seen: list[str] = field(default_factory=list)
    preview_name: str = ""
    next_choice: str = ""
    pending_plan: dict = field(default_factory=dict)
    recipients: dict = field(default_factory=dict)
    shown_names: dict = field(default_factory=dict)
    previews: list[str] = field(default_factory=list)
    preview_snapshot: dict = field(default_factory=dict)
    budget: int | None = None
    category: str | None = None

    def clear_selection_artifacts(self):
        """换人或换品类后，旧候选、排除项和待确认卡片都不再适用。"""
        self.seen, self.excluded_skus = [], []
        self.cards, self.inspected, self.recent, self.previews = [], [], [], []
        self.preview_name = ""
        self.next_choice = ""
        self.pending_plan = {}
        self.recipients = {}
        self.preview_snapshot = {}
        self.guide, self.last_event, self.offer, self.adjustments = {}, {}, {}, {}

    def __post_init__(self):
        self.requirements = upgrade(self.requirements)

    def remember(self, question, result):
        """个人业务查询留操作摘要，避免旧快照冒充实时状态。"""
        # 顾客看到的原文由 transcript 保存。模型历史仅保留建议和稳定配置，
        # 按已绑定的字段移除易变数字，避免下一次比较时把过期报价当成实时售价。
        text = result["answer"]
        if result.get("products"):
            if result.get("action") == "purchase":
                text = "展示了加购预览，未执行交易。"
            else:
                # 比较结论和差价也属于本轮报价，不能在下一轮当成当前关系。
                text = "\n".join(line for line in text.splitlines() if "价格与上次展示的 " not in line and "差价 " not in line and not line.startswith(
                    ("第一款贵 ", "第二款贵 ", "两款价格相同。", "如果优先考虑省钱，", "如果优先考虑较高的价格，")
                ))
                for fact in result.get("fact_refs", ()):
                    if fact["field"] in {"price", "stock"}:
                        text = text.replace("，" + fact["display"], "")
        text = text[:1200]
        if result.get("adjustments"):
            text += "\n上次建议（未采纳，需重新查价）：" + " / ".join(a["label"] for a in result["adjustments"])
        if result["tools"] and result["tools"][-1] in ("inspect_order", "retry_order_checks", "get_fulfillment", "review_cancel", "find_purchases", "list_my_orders", "service", "check_refund", "list_payment_records", "query_payment_status"):
            text = f"此前处理了 {result['tools'][-1]}，结果类型 {result['stop_reason']}。该轮已结束，历史结果不代表现状。"
        if result["products"]:
            cards = [{k: card[k] for k in ("name", "category")} for card in result["products"]]
            label = "待用户确认的加购预览" if result["action"] == "purchase" else "展示顺序"
            text += "\n" + label + json.dumps(cards, ensure_ascii=False)
        self.history.extend([dict(role="user", content=question), dict(role="assistant", content=text)])



class ContextStore:
    """在同一事件循环中同步取放。过期、容量淘汰或重启后都要求重新提供条件。"""

    def __init__(self, ttl=600, capacity=1024):
        self.ttl = ttl
        self.capacity = capacity
        self.entries = OrderedDict()

    def _expire(self):
        now = monotonic()
        while self.entries and next(iter(self.entries.values()))[0] <= now:
            self.entries.popitem(last=False)

    def save(self, token, context):
        self._expire()
        key = token_urlsafe(24)
        self.entries[key] = (monotonic() + self.ttl, sha256(token.encode()).digest(), deepcopy(context))
        if len(self.entries) > self.capacity:
            self.entries.popitem(last=False)
        return key

    def load(self, token, key):
        self._expire()
        item = self.entries.get(key)
        if not item or item[1] != sha256(token.encode()).digest():
            return None
        return deepcopy(item[2])
