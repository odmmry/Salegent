"""工具协议。业务状态和控制流分开，同一个状态既能参与下一步决策，也能作为只读接口的最终结果。"""
from dataclasses import dataclass
from enum import StrEnum

from app.rag.evidence import evidence_packet


class Status(StrEnum):
    SUCCESS = "SUCCESS"
    NO_MATCH = "NO_MATCH"
    MISSING_INFORMATION = "MISSING_INFORMATION"
    CONFLICT = "CONFLICT"
    UNVERIFIED = "UNVERIFIED"
    UNAVAILABLE = "UNAVAILABLE"
    CONFIRMATION_REQUIRED = "CONFIRMATION_REQUIRED"
    FORBIDDEN = "FORBIDDEN"


@dataclass(frozen=True)
class Stop:
    """已核实的结果、确认卡、权限或运行边界。"""
    reason: str
    answer: str | None = None


@dataclass(frozen=True)
class Feedback:
    """可恢复的问题。reason 用于前端兼容，code 是具体原因，facts 只包含可交给模型的字段。"""
    reason: str
    code: str
    facts: dict


# 工具成功时直接返回数据。其他情况显式归类，避免把未知错误伪装成成功。
_TERMINAL = {
    "partial": Status.UNVERIFIED,
    "payment_review": Status.SUCCESS,
    "payment_unverified": Status.UNVERIFIED, "payment_unavailable": Status.UNAVAILABLE,
    "answered": Status.SUCCESS, "preview": Status.CONFIRMATION_REQUIRED,
    "cancel_preview": Status.CONFIRMATION_REQUIRED,
    "refund_preview": Status.CONFIRMATION_REQUIRED, "refund_unverified": Status.UNVERIFIED,
    "manage": Status.CONFIRMATION_REQUIRED, "login_required": Status.FORBIDDEN,
    "forbidden": Status.FORBIDDEN, "invalid_call": Status.FORBIDDEN,
    "unavailable": Status.UNAVAILABLE, "timeout": Status.UNAVAILABLE,
    "not_found": Status.NO_MATCH, "empty": Status.NO_MATCH,
    "clarify": Status.MISSING_INFORMATION,
}
_ISSUES = {
    Status.NO_MATCH: {"no_matches", "no_alternatives", "delisted", "no_orders", "order_not_found",
                      "empty_cart", "no_refund_records"},
    Status.MISSING_INFORMATION: {"category_unknown", "missing_position", "invalid_position",
                                 "no_selection", "ambiguous_order", "missing_release", "missing_platform", "missing_interface"},
    Status.CONFLICT: {"invalid_retry_scope", "invalid_filters", "priority_unbound", "out_of_stock", "requirement_mismatch", "needs_permission", "invalid_selection",
                      "product_mismatch", "release_mismatch", "wrong_reference", "software_conflict"},
    Status.UNVERIFIED: {"software_no_match", "interface_unverified", "no_reference", "invalid_citation"},
    Status.UNAVAILABLE: {"store_unavailable", "orders_unavailable", "guide_unavailable"},
}
ISSUE_STATUS = {code: status for status, codes in _ISSUES.items() for code in codes}


@dataclass(frozen=True)
class ToolResult:
    """运行时唯一的工具结果。终止文案仅交给渲染层，不会再发给模型。"""
    status: Status
    data: dict
    issue: str | None = None
    reason: str | None = None
    final: Stop | None = None

    @classmethod
    def from_output(cls, value: dict | Stop | Feedback):
        if isinstance(value, Stop):
            return cls(_TERMINAL[value.reason], {}, reason=value.reason, final=value)
        if isinstance(value, Feedback):
            return cls(ISSUE_STATUS[value.code], value.facts, value.code, value.reason)
        if isinstance(value, dict) and "error" not in value:
            return cls(Status.SUCCESS, value)
        raise ValueError("工具须明确声明异常的类型和处理方式")

    def observation(self):
        if self.final is not None:
            raise ValueError("终止结果不允许写入模型上下文")
        data = self.data
        if self.issue in {"no_reference", "invalid_citation", "guide_unavailable"}:
            # 保留无匹配、引用被拒和服务故障的区别，三者都没有可用正文。
            data = {**data, **evidence_packet()}
        return {"status": self.status.value, "issue": self.issue, "data": data}
