"""选购工具的参数模型、页面引用和推荐数量约束。"""

import re
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.runtime.loop import Arguments
from app.shopping.attributes import AttributeFilter, Code, Preference
from app.shopping.shortlist import Diversity
from app.shopping.software import Software


class Page(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["product", "cart", "order", "refund"]
    sku: str | None = Field(None, max_length=100)
    order_id: UUID | None = None


class Recall(Arguments):
    keyword: str = Field(
        min_length=1, max_length=50, description="用户原话中的短关键词，如软件名、专业或品牌"
    )


PriorityList = Annotated[list[Code], Field(min_length=1, max_length=12)]


class Needs(Arguments):
    brand: str | None = Field(
        None,
        min_length=1,
        max_length=100,
        description="仅当用户限定单一品牌时填 get_product_schema 中的品牌原名。想看不同品牌时清除旧 brand。",
    )
    preferences: list[Preference] | None = Field(
        None,
        max_length=12,
        description="希望更轻、更便宜等只影响排序。按优先级列出全部数值偏好，field 用品类属性代码或 price，direction 为 min 越小越好、max 越大越好。未变省略，全部取消传 []。只有预算不设偏好。",
    )
    filters: list[AttributeFilter] | None = Field(
        None,
        min_length=1,
        max_length=12,
        description="先查 get_product_schema，再按该品类字段和单位提交硬条件。布尔值用 true/false。按字段更新，范围同时传上下界。容量统一用 GB，1TB=1000GB。系统系列可按 starts_with 或 not_starts_with 匹配。",
    )
    remove_filters: list[Code] | None = Field(None, max_length=12, description="仅撤销用户明确放弃的属性代码")
    reset: bool = Field(
        False, description="另开选购任务或换购买对象时为 true，即使同品类。普通改口或换款不用。"
    )
    clear: list[
        Literal[
            "brand",
            "preferences",
            "filters",
            "budget_yuan",
            "category",
            "purpose",
            "must",
            "prefer",
            "software",
            "also_required",
        ]
    ] = Field(default_factory=list, description="用户明确撤销的条件")
    software: Software | None = Field(
        None, description="用户明确要求本机原生运行的软件或接口，完整客户端省略 feature。只问兼容性不填"
    )
    also_required: list[Software] | None = Field(
        None, max_length=3, description="除了 software 之外同时必须本机运行的其他软件，变更时填全部附加项"
    )
    purpose: str | None = Field(None, max_length=180, description="用途或专业背景")
    must: str | None = Field(
        None,
        max_length=300,
        description="仅记录结构化字段不能校验的硬要求，如必用软件、实测续航；勿重复预算、品类或已结构化的属性",
    )
    priority: Code | PriorityList | None = Field(
        None,
        description="冲突时优先保留哪项门槛。只用当前 gte/lte 属性代码或 budget_yuan，单项填字段名，多项按从高到低填完整数组。取消排序填 balanced。仅列条件未表达优先级时省略",
    )
    priority_quote: str | None = Field(
        None,
        min_length=2,
        max_length=160,
        description="设置或取消 priority 时摘录本轮表达该优先级的原话，其余省略",
    )
    prefer: str | None = Field(
        None,
        max_length=240,
        description="不能数值化的软偏好。意向、倾向、想买但还在询问是否合适的系统写在这里，不用于过滤",
    )
    category: str | None = Field(None, max_length=60, description="商城品类 ID，沿用当前品类时省略")
    budget_yuan: int | None = Field(None, ge=0, description="用户明确给出的总价上限，元")

    @field_validator("priority")
    @classmethod
    def validate_priority(cls, value):
        if isinstance(value, list):
            if len(set(value)) != len(value) or "balanced" in value:
                raise ValueError("优先项不能重复")
            if len(value) == 1:
                return value[0]
        return value


class Search(Needs):
    rank_quote: str | None = Field(
        None, min_length=2, max_length=160,
        description="仅当顾客明确要求按数值排序、最值或前几名时，摘录本轮排序原话，同时按优先级传 preferences。普通推荐、偏好和核价时省略。",
    )
    display_limit: int | None = Field(
        ge=1,
        le=3,
        description="单选填1。只有用户想看多款或比较时才填2或3。普通选购未指定数量填null，默认只推荐首选。",
    )
    diversity: Diversity | None = Field(
        None,
        description="本轮展示策略。要求不同型号用 spu，不同品牌用 brand，同款多配置用 none。省略时优先不同型号。只看某品牌另填 brand。",
    )
    alternatives: bool = Field(
        False, description="用户要求换一款、看别的机型时为 true，沿用原条件并排除已展示机型"
    )
    inspect_only: bool = Field(
        False, description="仅复核当前商品页或已展示卡片，不改需求。只提到型号时不能用此模式"
    )

    @model_validator(mode="before")
    @classmethod
    def legacy_diversity(cls, values):
        """旧评测和历史工具调用仍可重放。模型只会看到新的三选一参数。"""
        if isinstance(values, dict) and "distinct_models" in values:
            values = dict(values)
            old = values.pop("distinct_models")
            if type(old) is not bool or "diversity" in values:
                raise ValueError("请只指定一种去重策略")
            values["diversity"] = "spu" if old else "none"
        return values

    @property
    def policy(self) -> Diversity:
        return "none" if self.inspect_only else self.diversity or "spu"

    @property
    def limit(self):
        """普通推荐默认给一个首选。核对原卡片时允许比较整组。"""
        return self.display_limit or (3 if self.inspect_only else 1)


def requested_count(question):
    """只解析本轮明确的推荐数量。比较序号、历史数量和多个相互矛盾的数字留给模型澄清。"""
    tokens = re.findall(
        r"(?:推荐|对比|比较|挑|换|选|找|看看|列出|给)(?:我|出|个|另外|再|别的|其他|一下|来|看|\s)*([一两二三123])\s*(?:款|台|个型号|种配置)",
        question,
    )
    counts = {int(c) if c.isdecimal() else {"一": 1, "两": 2, "二": 2, "三": 3}[c] for c in tokens}
    return counts.pop() if len(counts) == 1 else None


class Comparison(Preference):
    sku: str = Field(min_length=1, max_length=128, description="有证据支持、在两款展示商品中的首选 SKU")


class Cutoff(Arguments):
    op: Literal["lt", "lte", "gt", "gte", "eq"]
    value: float = Field(ge=0, le=1_000_000, allow_inf_nan=False)


class Limit(Cutoff):
    field: Code
    matched: list[str] | None = Field(None, max_length=2,
        description="单看本条件，逐个比较数值，列出符合本条的全部 SKU。不是最终交集。")


class PairPlan(Arguments):
    limits: list[Limit] = Field(default_factory=list, max_length=4,
        description="两款各自必须满足的数值门槛。按目录单位换算。仅硬性条件，价差不放这里。")
    priorities: list[Preference] = Field(default_factory=list, max_length=4,
        description="合格后按优先级排序，前一项相等才看下一项。即使超出允许价差也先填原本看重的属性。")
    extra_yuan: Cutoff | None = Field(None,
        description="仅在愿为更优属性多付有限差价、超出则选低价时填写。比较较贵款减便宜款的差额，严格小于 lt，含上限 lte。")

    eligible_skus: list[str] | None = Field(None, max_length=2,
        description="逐款检查所有硬门槛，写全合格 SKU。每项都要满足。没有门槛则两款均合格；都不合格为 [] 并填 no_match=true。")
    premium_ok: bool | None = Field(None,
        description="仅有价差上限时填。差价小于上限=true，大于=false，相等时 lt=false、lte=true。false 时选价格低者，依据 price min。")


class Selection(Arguments):
    plan: PairPlan | None = Field(None,
        description="只在比较两款且用户要选出结论时，先拆分硬限制、偏好和允许价差，再用 comparison 独立提交你的判断。没有可核实依据时仅填 unknown。")
    no_match: bool = Field(False, description="已确认两款都不符合硬要求时为 true，缺资料请用 unknown。")
    comparison: Comparison | None = Field(
        None,
        description="比较两款时提交推荐 SKU、决定取舍的数值字段 field 及方向 direction（min 越小越好，max 越大越好）。只用可比较的 price 或品类属性。平局、依据不足或只展示时省略。",
    )
    skus: list[str] = Field(max_length=3, description="优先遵守指定展示次序或 ranked_skus；没有指定时按推荐顺序。两款比较时首选由 comparison.sku 单独指定，不要为推荐而交换卡片。")
    focus: list[Code] = Field(
        default_factory=list,
        max_length=5,
        description="仅选 price、stock、brand 或候选 specs 的属性代码，按用户关心程度排序",
    )
    unknown: list[Literal["续航", "软件兼容性", "游戏帧率", "实测性能", "口碑", "其他要求"]] = Field(
        default_factory=list, max_length=4, description="用户关注但目录无法查证的内容"
    )
    explanation: str | None = Field(
        None,
        max_length=500,
        description="两款比较用 comparison，不写自由比较理由。其他场景可给建议，勿写数值、库存或交易结果。需要引用时另起一行写 {{product_1.price}} 等，按展示顺序从1起，只引用 focus 字段",
    )


class Purchase(Arguments):
    source: Literal["recommendation", "inspection", "page"] | None = Field(
        None,
        description="购买目标来源。原推荐用 recommendation，刚单独核对的卡片用 inspection，明确引用详情页用 page。指代不清时先询问。",
    )
    position: int | None = Field(None, ge=1, description="用户明确选择的商品序号，从 1 开始。未指明时省略。")


class Service(Arguments):
    topic: Literal["cart", "refunds", "manage", "checkout"]
    all_refunds: bool = Field(False, description="仅用户明确要看所有订单的退款记录时开启，默认优先查当前订单")
