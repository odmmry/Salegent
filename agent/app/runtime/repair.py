"""一次请求内的纠错额度。只对已授权的可恢复输出生效，不扩大工具调用或推理预算。"""

from dataclasses import dataclass, field

from app.infrastructure import observability as obs

# 对同一类问题换个表现形式也不能绕过一次上限。
_STAGE = {
    "invalid_args": "arguments",
    "invalid_retry_scope": "arguments",
    "missing_cards": "delivery",
    "duplicate_catalog": "delivery",
    "invalid_selection": "delivery",
    "missing_citation": "citation",
    "citation_shape": "citation",
    "unverified_claim": "facts",
    "repeat_with_result": "answer",
}


@dataclass
class Repairs:
    max_rounds: int
    used: dict[str, str] = field(default_factory=dict)
    blocked: bool = False
    reported: bool = False

    def request(self, reason, step):
        stage = _STAGE[reason]
        allowed = step < self.max_rounds and len(self.used) < 2 and stage not in self.used
        if allowed:
            self.used[stage] = reason
        else:
            self.blocked = True
        obs.event(
            "output_check",
            outcome="retry" if allowed else "failed",
            reason=reason,
            stage=stage,
            round=step,
            remaining=max(0, self.max_rounds - step),
        )
        return allowed

    def finish(self, reason, steps):
        if self.reported or not (self.used or self.blocked):
            return
        self.reported = True
        # “通过”仅表示后续输出通过运行时约束。任务正确性由独立评测判定。
        ok = not self.blocked and reason in {
            "answered",
            "preview",
            "refund_preview",
            "cancel_preview",
            "payment_review",
        }
        outcome = "accepted" if ok else "stopped"
        obs.repairs.labels(outcome).inc()
        obs.event("repair_result", outcome=outcome, count=len(self.used), round=steps, reason=reason)
