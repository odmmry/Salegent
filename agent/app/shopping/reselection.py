"""跨任务衔接。售后试算和选购预算分开保存，只有用户的卡片操作能将两者关联。"""
from secrets import token_urlsafe
from time import time
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field
from app.infrastructure import observability as obs
from app.tools.refund_options import RefundOptions


class Reprice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    nonce: str = Field(min_length=16, max_length=48)
    extra: int = Field(ge=0, le=1000000)


def basis(options: RefundOptions):
    """一件原商品才能确定换购基准。多件订单需要选择商品或另行指定总预算。"""
    if options.mode not in {"RETURN", "WHOLE"} or len(options.items) != 1:
        return None
    item = options.items[0]
    if item.quantity != 1 or (options.mode == "RETURN" and item.returnable != 1):
        return None
    return dict(order=str(options.orderId), mode=options.mode, sku=item.skuId, fen=item.unitFen)


def offer(ctx, options, extra):
    snapshot = basis(options)
    if not snapshot:
        return None
    ctx.offer = dict(snapshot, nonce=token_urlsafe(18), expires=int(time())+600)
    return dict(nonce=ctx.offer["nonce"], baseFen=snapshot["fen"], extra=extra)


async def convert(ctx, action, orders):
    """消费会话内一次性提案。额度变化时中止，旧卡不能覆盖已修改的选购条件。"""
    saved = ctx.offer
    if not saved or saved.get("nonce") != action.nonce or saved["expires"] <= time():
        return None
    checked = await orders.refund_options(UUID(saved["order"]))
    fresh = basis(checked["options"]) if "options" in checked else None
    if not fresh or any(saved[k] != v for k,v in fresh.items()):
        obs.event("budget_rechecked", outcome="stale")
        return None
    total = fresh["fen"] + action.extra * 100
    # catalog 支持整数元。向下取整绝不突破顾客确认的上限。
    ctx.budget = total // 100
    ctx.excluded_skus = [fresh["sku"]]
    ctx.cards.clear()
    ctx.inspected.clear()
    ctx.recent.clear()
    ctx.previews.clear()
    ctx.seen.clear()
    ctx.offer = {}
    ctx.order_id = fresh["order"]
    obs.event("budget_rechecked", outcome="verified")
    return f"按试算 ¥{fresh['fen']/100:,.2f} 加 ¥{action.extra:,}，选购上限 ¥{ctx.budget:,}。尚未退货或退款。"
