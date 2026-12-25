"""扣款调查卡片。金额由商城和模拟网关核对，工单答复不回传给模型。"""
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator


def yuan(fen: int) -> str:
    return f"¥{Decimal(fen)/100:,.2f}"


class Ticket(BaseModel):
    ticketId: UUID
    reply: str | None = None


class PaymentReview(BaseModel):
    orderId: UUID
    dueFen: int = Field(gt=0)
    attempts: int = Field(ge=0)
    recorded: int = Field(ge=0, le=1)
    failed: int = Field(ge=0)
    verdict: Literal["LOCAL", "SINGLE", "NONE", "EXCESS", "PENDING", "UNAVAILABLE", "MISMATCH"]
    charges: int | None = None
    grossFen: int | None = None
    excessFen: int | None = None
    refundedFen: int = Field(ge=0)
    pendingRefundFen: int = Field(ge=0)
    ticket: Ticket | None = None

    @model_validator(mode="after")
    def consistent(self):
        if self.recorded + self.failed > self.attempts or self.refundedFen + self.pendingRefundFen > self.dueFen:
            raise ValueError("商城汇总不一致")
        if self.verdict in {"EXCESS", "SINGLE", "NONE"}:
            n = self.charges
            if n is None or not 0 <= n <= self.attempts:
                raise ValueError("收款笔数无效")
            if self.verdict != ("EXCESS" if n > 1 else "SINGLE" if n else "NONE"):
                raise ValueError("核查结果与笔数不一致")
            if n <= 1 and n != self.recorded:
                raise ValueError("渠道与商城收款笔数不一致")
            if self.grossFen != n * self.dueFen or self.excessFen != max(0, self.grossFen-self.dueFen):
                raise ValueError("核查金额不一致")
        elif any(v is not None for v in (self.charges, self.grossFen, self.excessFen)):
            raise ValueError("未核实的账单不能给出渠道金额")
        return self

    def explain(self) -> str:
        lines = [f"订单尾号 {str(self.orderId)[-8:]}，应付 {yuan(self.dueFen)}。"]
        if self.verdict == "EXCESS":
            lines.append(f"模拟支付平台有 {self.charges} 笔不同的成功交易，合计 {yuan(self.grossFen)}，"
                         f"比订单应付多 {yuan(self.excessFen)}（退款前）。请由客服核对原交易，无需再次付款或发起整单退货。")
        elif self.verdict == "SINGLE":
            lines.append(f"模拟支付平台只查到 1 笔成功收款，金额为 {yuan(self.grossFen)}。")
            if self.failed:
                lines.append(f"另有 {self.failed} 次失败尝试，未计入收款。")
            lines.append("如果账单仍显示两笔已扣款，请保留交易凭证并申请人工核查。")
        elif self.verdict == "NONE":
            lines.append("这笔订单暂未查到成功收款。若账单显示扣款，请保留凭证并申请核查。")
        else:
            lines.append({
                "LOCAL": f"商城记录了 {self.attempts} 次支付尝试，{self.recorded} 笔成功。尚未核对平台账单，不能据此判断重复扣款。",
                "PENDING": "支付结果仍在核实，请勿重复付款。稍后可重新查询。",
                "UNAVAILABLE": "暂时无法连接模拟支付平台核实全部流水，不能判断是否重复扣款。请稍后重查或申请人工核查。",
                "MISMATCH": "商城和支付平台的记录未能核对一致，暂时无法确认实际扣款笔数。请申请人工核查。",
            }[self.verdict])
        if self.pendingRefundFen:
            lines.append(f"本单另有 {yuan(self.pendingRefundFen)} 售后申请处理中，尚未确认到账。")
        if self.refundedFen:
            lines.append(f"本单已有 {yuan(self.refundedFen)} 退款回执。")
        if (self.pendingRefundFen or self.refundedFen) and self.verdict == "EXCESS":
            lines.append("以上售后记录不能证明多扣款项已退回。")
        if self.ticket:
            lines.append("该订单已有核查工单，" + ("客服已答复。" if self.ticket.reply else "等待客服答复，无需重复提交。"))
        return "\n".join(lines)
