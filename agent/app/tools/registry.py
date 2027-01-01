"""Agent 工具注册入口。先看 shopping_tools 和 build_tools，再跟到各领域实现。"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date
from uuid import UUID

from pydantic import Field

from app.rag.guide_groups import GroupedConsultation
from app.runtime import parallel as read_batch
from app.runtime.loop import Arguments, Stop, Tool
from app.shopping import group_choice
from app.shopping.display_protocol import model_view
from app.shopping.attributes import SchemaRequest
from app.shopping.schemas import Needs, Purchase, Search, Selection, Service
from app.shopping.software import Inquiry
from app.tools.research import Research
from app.tools.support import support_tool


class ByDay(Arguments):
    day: date


class ById(Arguments):
    order_id: UUID


class AfterSale(ById):
    extra_yuan: int | None = Field(
        None, ge=0, le=1000000, description="退后重选时用户明确愿意追加的元数。仅用于预填，不能填总价"
    )


def shopping_tools(shop) -> dict[str, Tool]:
    """导购工具按本轮状态构建。历史原话及长期方案由 catalog 和 memory 按会话补充。"""
    tools = {
        "check_software": Tool(
            Inquiry,
            "仅限单独咨询 AutoCAD 接口，不保存购物条件。明确要求挑选商品时用 catalog(software=...)，该工具也会核对接口。",
            shop.inquire,
            repair_args=True,
        ),
        # catalog 已记录了本轮条件。等下一轮再开放单独更新，避免在展示前清空已核实的候选。
        "update_needs": Tool(
            Needs,
            "记录需求，不交易。有待选方案时更改排序会自动重新试算。要推荐时由 catalog 一次更新和查询。",
            shop.revise,
            repair_args=True,
            available=lambda: not shop.candidates and not shop.adjustments,
        ),
        "prepare_purchase": Tool(
            Purchase,
            "顾客已选定某款并要确认配置、明确要买、加购或预览时生成确认卡，不写入。指定机型查库存、问价或看商品卡用 catalog。",
            shop.purchase,
            available=shop.has_purchase_target,
        ),
        "catalog": Tool(
            Search,
            "选购时一次提交变化和必用软件，复核已有卡片或商品页用 inspect_only。返回候选后须用 show_products 展示，遵守 display.limit。change_sets 由卡片展示，只需简短邀请核对。",
            shop.catalog,
            repair_args=True,
            repeat_hint=lambda result: result.data.get("guidance")
            if result.data.get("change_sets")
            else None,
        ),
        "show_products": Tool(
            Selection,
            "只选 catalog 返回的 SKU。用 focus 列事实字段，unknown 标明缺少的依据。比较两款时用 comparison，依据缺失时只填 unknown，不得从容量推断续航、从配置推断实测性能。无匹配选空数组。",
            shop.select,
            schema_view=lambda spec: model_view(shop, spec),
            repair_args=True,
            available=lambda: bool(shop.candidates),
        ),
        "service": Tool(
            Service,
            "查看购物车或退换货进度，checkout 核对购物车并提供下单确认入口。manage 只引导取消订单。换货、退款退货资格及申请请用 check_refund。",
            shop.service,
            available=lambda: shop.signed_in,
        ),
        "request_login": Tool(
            Arguments,
            "游客访问个人业务前显示登录入口，不读取任何个人信息。",
            shop.login,
            available=lambda: not shop.signed_in,
        ),
    }

    tools["get_product_schema"] = Tool(
        SchemaRequest,
        "查询任一品类可筛选的属性、单位及操作符。指定商品规格前先查，按返回的 id 和字段填 filters。",
        shop.attributes.describe,
        repair_args=True,
    )
    return tools


@dataclass(frozen=True)
class OrderActions:
    """传入本轮订单动作与实时状态读取函数，确保查单后可用工具能随结果变化。"""

    by_day: Callable
    fulfillment: Callable
    inspect: Callable
    review_cancel: Callable
    billing: Callable
    purchases: Callable
    check_refund: Callable
    allowed_order: Callable
    target: Callable
    has_current: Callable[[], bool]
    has_order: Callable[[], bool]
    in_review: Callable[[], bool]


def build_tools(*, question, context, shopping, supplied_ids, refresh, actions: OrderActions):
    """统一组装订单、导购和知识工具。返回新字典，不共享不同用户的可执行动作。"""
    consultation = research = None
    hint = ""
    tools = {
        "list_my_orders": Tool(
            read_batch.LookupDay if shopping else ByDay,
            "按下单日期查询本人订单。日期格式 YYYY-MM-DD。",
            actions.by_day,
        ),
        "get_fulfillment": Tool(
            ById,
            "用明确的订单 UUID 查询本人订单发货状态和物流事件。",
            actions.fulfillment,
            actions.allowed_order,
            available=actions.has_order,
        ),
    }
    if shopping:
        pending = read_batch.PendingReads.restore(context.pending_reads, actions.target())
        if not pending or not shopping.signed_in:
            context.pending_reads = {}
        if not shopping.signed_in:
            tools.clear()
        else:
            tools["inspect_order"] = Tool(
                read_batch.InspectOrder,
                "并行查同一订单的物流 delivery、退货资格 eligibility、退款记录 refunds 和本人购物车 cart。只查所需项。",
                actions.inspect,
                actions.allowed_order,
                repair_args=True,
                available=lambda: bool(actions.target()) and not actions.in_review(),
            )
            if pending:

                async def retry_checks(args):
                    if not pending.valid_for(actions.target()):
                        context.pending_reads = {}
                        read_batch.resume_result("blocked", 0, 0)
                        return Stop("clarify", "上次查询已过期，请重新指定要查询的项目。")
                    return await read_batch.resume(pending, args, actions.inspect, context)

                tools["retry_order_checks"] = Tool(
                    read_batch.SelectRetry if len(pending.parts) > 1 else read_batch.Retry,
                    "用户要求补查时使用。只查指定的待查项，没指定子集时列出全部待查项。",
                    retry_checks,
                    repair_args=True,
                    available=lambda: not actions.has_current()
                    and actions.target() == str(pending.order_id)
                    and not actions.in_review(),
                )
                labels = "、".join(f"{read_batch.LABELS[k]}({k})" for k in pending.parts)
                hint = (f"当前订单待核实：{labels}。仅用户要求继续核对时调用 retry_order_checks，"
                        "无需重新查单。只补查指定项，未选项保留。闲聊不触发查询。")
                if pending.coherent:
                    hint += "状态冲突，仅在用户同意完整复核时一次提交全部待查项。"

            def payment_target():
                return actions.has_order() and len(supplied_ids) <= 1

            tools["review_cancel"] = Tool(
                ById,
                "取消待付款订单前核对状态，展示确认入口，不修改订单。",
                actions.review_cancel,
                actions.allowed_order,
                available=payment_target,
            )
            tools["list_payment_records"] = Tool(
                ById,
                "查本人订单的商城支付尝试、失败和成功次数。不能证明平台实际收款笔数。",
                lambda args: actions.billing(args, False),
                actions.allowed_order,
                available=lambda: payment_target() and not actions.in_review(),
            )
            tools["query_payment_status"] = Tool(
                ById,
                "核查扣款、查重、处理支付争议或查看核查工单。核对商城与平台流水及关联售后，返回核查卡片，不退款。",
                lambda args: actions.billing(args, True),
                actions.allowed_order,
                available=payment_target,
            )
            tools["find_purchases"] = Tool(
                read_batch.Lookup,
                "用户明确说上次买的、之前购买的等历史购买但没有日期或订单号时定位本人已购订单。",
                actions.purchases,
                available=lambda: not actions.has_current() and not supplied_ids,
            )
            tools["check_refund"] = Tool(
                AfterSale,
                "核查指定订单可否同款换货、退货、退款及可退金额，提供申请表单，不提交。退款进度另用 service。",
                actions.check_refund,
                actions.allowed_order,
                available=actions.has_order,
            )
            if pending:
                for name, schema in (("find_purchases", read_batch.NewLookup), ("list_my_orders", read_batch.NewLookupDay)):
                    tools[name] = replace(tools[name], args=schema, repair_args=True,
                                          validation_context={"user_message": question})
        tools.update(shopping.tools)
        hint += group_choice.install(shopping, tools)
        from app.tools import alternatives

        hint += alternatives.install(shopping, tools)
        consultation = GroupedConsultation(question, context.history, previous=context.guide)
        context.guide = consultation.scope
        tools["search_guide"] = consultation.tool()
        tools["search_support"] = support_tool()
        research = Research(question, context.history, shopping.page)
        if research.enabled:
            tools["research"] = research.tool()
        if shopping.confirmed_search:
            # 点击重选/恢复时顾客已指定这一步。限制本次请求，下一条自然语言仍开放正常工具。
            tools = {
                "catalog": replace(tools["catalog"], available=lambda: not shopping.confirmed_searched),
                "show_products": tools["show_products"],
            }
    if refresh:
        tools.pop("list_my_orders", None)
    return tools, consultation, research, hint
