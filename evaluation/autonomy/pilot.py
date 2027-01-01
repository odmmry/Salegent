"""仅供首批已归档试验。还原当时的菜单和提交参数，不向现版本暴露旧工具。"""

from pydantic import Field
from app.runtime.loop import Tool
from app.shopping import group_choice as gc


HINT = """原推荐和最近核对是两种引用。顾客要在原清单里重新挑时，先用 catalog(inspect_only=true) 取齐原商品，不用新搜索或排名，预算和条件留到 decide_shortlist 里判断。只查第几款的价格库存则用 inspect_only 后 show_products。换品类或明确要求全店重找才重新搜索。要买但没选定就先问是哪款。实测材料缺失时直说无法核实，不挑赢家。"""


class PilotDecision(gc.Decision):
    eligible_skus: list[str] = Field(max_length=3, description="仅有货且通过全部硬条件的原商品")


def install(shop, tools):
    if not gc.enabled(shop):
        return ""
    tools["decide_shortlist"] = Tool(
        PilotDecision,
        "仅在顾客让你从原三款按明确数值条件推荐一款时提交。核对合格集合与选择，只展示首选，不交易。",
        lambda args: gc.decide(shop, args),
        available=lambda: gc.ready(shop),
        repair_args=True,
    )
    return HINT


def intermediate(shop, tools):
    if not gc.enabled(shop):
        return ""
    tools["review_options"] = Tool(
        gc.Review,
        "只读。顾客想按指标选一款时读取完整对比范围，不预排、不按新条件提前过滤。指定序号查价不走这里。",
        lambda args: gc.review(shop, args),
        available=lambda: not shop.candidates and not shop.failed_constraints,
        repair_args=True,
    )
    tools["decide_shortlist"] = Tool(
        gc.Decision,
        "提交你的合格集合、完整规则和唯一推荐。价格上限含等号，数值条件限可核实属性，偏好依次打破平局。",
        lambda args: gc.decide(shop, args),
        available=lambda: gc.ready(shop),
        repair_args=True,
    )
    return gc.HINT
