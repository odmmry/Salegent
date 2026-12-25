"""本人订单的只读售后试算。公共回复和表单来自同一结果，不接受模型生成的金额、额度或收款信息。"""
from typing import Literal
from uuid import UUID
from pydantic import BaseModel, Field, model_validator


class RefundItem(BaseModel):
    skuId: str
    name: str
    specs: str
    quantity: int = Field(gt=0)
    unitFen: int = Field(ge=0)
    returnable: int = Field(ge=0)
    exchangeable: int = Field(default=0, ge=0)
    processing: bool


class RefundOptions(BaseModel):
    orderId: UUID
    status: str
    mode: Literal["WHOLE", "RETURN", "NONE", "UNVERIFIED"]
    wholeFen: int = Field(ge=0)
    items: list[RefundItem]

    @model_validator(mode="after")
    def check_snapshot(self):
        if len({item.skuId for item in self.items}) != len(self.items):
            raise ValueError("重复配置")
        if any(i.exchangeable > i.returnable or i.returnable > i.quantity or (i.returnable and (i.processing or not i.unitFen)) for i in self.items):
            raise ValueError("可退数量与订单不一致")
        if self.mode == "WHOLE":
            if (self.status != "PAID" or not self.wholeFen
                    or self.wholeFen != sum(i.quantity * i.unitFen for i in self.items)):
                raise ValueError("整单金额无法核实")
        elif self.wholeFen:
            raise ValueError("售后模式与金额不一致")
        if (self.mode == "RETURN") != any(i.returnable for i in self.items):
            raise ValueError("售后模式与数量不一致")
        if self.mode == "RETURN" and self.status not in ("DELIVERED", "COMPLETED"):
            raise ValueError("未确认收货状态")
        return self

    def explain(self):
        prefix = f"尾号 {str(self.orderId)[-8:]} 的订单"
        if self.mode == "WHOLE":
            return prefix + f"尚未打包，可申请整单退款，预计 ¥{self.wholeFen/100:,.2f}。提交后需要商家审核。"
        if self.mode == "RETURN":
            if any(i.exchangeable for i in self.items):
                return prefix + "可申请退货退款或同款换货。请选售后方式，核对数量后再提交。换货需审核库存，寄回验收后补发，不退款。"
            return prefix + "可按商品申请退货。请核对配置和数量，审核通过后寄回，商家验收后再退款。"
        if self.mode == "UNVERIFIED":
            return prefix + "暂时无法核实收款记录，请联系人工客服核对。"
        if any(i.processing for i in self.items):
            return prefix + "已有售后在处理中，目前没有其他可退商品。可查看退款进度。"
        if self.status in {"SHIPPING", "SHIPPED", "IN_TRANSIT"}:
            return prefix + "已进入打包或配送阶段，暂不支持拦截。签收后可以再查退货资格。"
        return prefix + {
            "PENDING_PAYMENT":"尚未付款，可在我的订单中取消。",
            "PAYMENT_VERIFYING":"正在核实支付结果，暂时不能申请退款。",
            "CLOSED":"已关闭，当前不能发起售后。",
            "AFTER_SALE":"已有售后在处理中，不能重复申请。可查看退款进度。",
            "REFUNDED":"已全额退款，不能重复申请。",
        }.get(self.status, "当前没有可申请售后的商品。")
