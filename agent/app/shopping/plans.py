"""模型选择下一步并提交比较规则。确定性执行不允许模型指定赢家，也不会购买。"""

from dataclasses import replace

from pydantic import Field

from app.runtime.loop import Arguments, Feedback, Stop, Tool
from app.shopping import group_choice as group
from app.shopping.schemas import Search, Selection


class Position(Arguments):
    position: int = Field(ge=1, le=3, description="原推荐顺序，从 1 开始")


def available(shop):
    return (
        group.enabled(shop)
        and group.supports_plan(shop)
        and not shop.candidates
        and not shop.failed_constraints
        and not shop.purchase_failed
        and shop.choice_lock is None
    )


async def ask(shop, _):
    if not available(shop) or len(shop.recent) != 3:
        return Stop("clarify", "请先确认想购买的商品。")
    return Stop("clarify", "你想买刚才列表中的哪一款？告诉我序号或型号就可以。")


async def inspect(shop, args):
    if not available(shop) or len(shop.recent) != 3:
        return Stop("clarify", "请先确认要核对的商品。")
    sku = shop.recent[args.position - 1]
    result = await shop.catalog(Search(inspect_only=True, display_limit=1))
    if not isinstance(result, dict):
        return result
    if sku not in shop.candidates:
        return Stop("clarify", "没有查到原位置对应的商品，请确认型号。")
    return await shop.select(Selection(skus=[sku], focus=["price", "stock"]))


async def apply(shop, args):
    """只在完整、同品类、无并列第一的候选集上返回一张卡。"""
    if not available(shop):
        return Stop("clarify", "请先确认本次选购范围。")
    data = await group.review(shop, group.Review(scope="category"))
    if not isinstance(data, dict):
        return data
    result = await group.evaluate_rules(shop, args)
    if isinstance(result, Feedback):
        # 不能让校验失败的候选经 show_products 直接展示。
        return Stop("clarify", "未能核实这些筛选条件，请确认预算、数值门槛及比较顺序。")
    keys, conditions, eligible = result
    if not eligible:
        return Stop("empty", "当前没有同时满足要求且有货的商品。需要调整条件吗？")
    best = min(eligible.values())
    winners = [sku for sku, score in eligible.items() if score == best]
    if len(winners) > 1:
        return Stop("clarify", "按这些条件仍有多款并列，你还希望优先比较哪项指标？")
    return await group.present(shop, args, winners[0], keys, conditions)


def install_actions(shop, tools):
    def ready():
        return available(shop)

    if len(shop.recent) == 3:
        tools["ask_which"] = Tool(
            Arguments,
            "顾客有购买意图但未说明具体哪件，先询问序号，不展示或预览。",
            lambda args: ask(shop, args),
            available=ready,
        )
        tools["inspect_position"] = Tool(
            Position,
            "仅核对原清单指定序号的现价和库存，保留原顺序，不生成购买预览。",
            lambda args: inspect(shop, args),
            available=ready,
            repair_args=True,
        )
    tools["apply_preferences"] = Tool(
        group.Rules,
        "重查全店同品类只挑一款。一次提交数值门槛和排序，系统核库存、筛选、逐级破平并展示。"
        "字段取原卡 configuration 或 price。重查也传完整规则。不能改品类或放宽旧条件。",
        lambda args: apply(shop, args),
        available=ready,
        repair_args=True,
    )
    tools["review_options"] = replace(
        tools["review_options"], description="从原三款选一款，或需要自己逐个比较候选时读取最新资料。"
    )
    tools["catalog"] = replace(
        tools["catalog"], description="常规浏览、换品类、排行榜、修改原条件或查询其他规格。自动排除缺货。"
    )
    reference = (
        "顾客提到想买但没指定对象时，先用 ask_which 确认哪款，不要替他猜预算或改问偏好。"
        "指定原序号只查价和库存用 inspect_position。原三款中比较用 review_options(original) 再 decide_shortlist。"
        if len(shop.recent) == 3
        else ""
    )
    return reference + (
        "顾客选定并明确要加购或预览才 prepare_purchase。"
        "全店同品类按明确的数值规则选一款首选 apply_preferences，一次提交全部门槛与偏好，沿用时也要填全，"
        "用原商品 configuration 字段，无需先取候选。缺实测依据不推测。"
    )
