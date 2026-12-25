"""购物车、结算和售后状态查询与结果展示。"""

from app.runtime.loop import Feedback, Stop
from app.shopping.schemas import Service

REFUNDS = dict(
    REVIEW="待审核",
    WAIT_RETURN="等待寄回",
    RETURNING="等待验收",
    REFUNDING="退款处理中",
    REFUNDED="已退款",
    REJECTED="已驳回或撤销",
    WAIT_RESHIP="已验收待补发",
    RESHIPPED="已补发待签收",
    EXCHANGED="换货完成",
)


async def service(shop, args: Service):
    if not shop.signed_in:
        return Stop("login_required")
    if args.topic == "manage":
        shop.action = "orders"
        return Stop(
            "manage", "我没有更改订单。取消订单、申请退款或退货，请前往“我的订单”选择对应商品并确认。"
        )
    data = await shop.read("cart" if args.topic == "checkout" else args.topic)
    if isinstance(data, Stop):
        if data.reason == "unavailable":
            return Feedback(
                "unavailable",
                "store_unavailable",
                dict(retry=False, guidance="服务暂不可用，说明未核实的内容，不可推断结果。"),
            )
        return data
    return shop.service_result(args, data)


def service_result(shop, args: Service, data):
    """直接查询和并行查询共用金额及售后提示；并行分支完成后才写页面动作。"""
    if args.topic in {"cart", "checkout"}:
        if not data["items"]:
            return Feedback("empty", "empty_cart", dict(items=[]))
        shop.action = "checkout" if args.topic == "checkout" and data.get("payableCount") else "cart"
        lines = [
            f"{i['name']} × {i['quantity']}" + ("（请核对商品状态）" if i["issue"] else "")
            for i in data["items"]
        ]
        return Stop("answered", "\n".join(lines + [f"可结算合计 ¥{data['totalFen'] / 100:,.2f}"]))
    if shop.refund_target and not args.all_refunds:
        data = [r for r in data if r["orderId"] == shop.refund_target]
    lines = [
        f"订单尾号 {r['orderId'][-8:]} · "
        + ("同款换货" if r.get("exchange") else f"¥{r['amountFen'] / 100:,.2f}")
        + f" · {REFUNDS.get(r['status'], '待核实')}"
        for r in data
    ]
    if not lines:
        return Feedback("empty", "no_refund_records", dict(records=[]))
    if shop.refund_target and not args.all_refunds:
        pending = [
            r
            for r in data
            if r["status"] in {"REVIEW", "WAIT_RETURN", "RETURNING", "REFUNDING", "WAIT_RESHIP", "RESHIPPED"}
        ]
        if any(r.get("skuId") is None for r in pending):
            lines.append("整单已有售后在处理中，不能重复申请。")
        elif pending:
            lines.append("同一配置的售后仍在处理中，不能重复申请。其他商品请单独核查可退数量。")
    shop.action = "orders"
    return Stop("answered", "\n".join(lines))
