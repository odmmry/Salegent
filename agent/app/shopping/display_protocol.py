"""只压缩发给模型的展示协议。执行始终用完整 Selection 校验。"""

import re
from app.shopping.pair import PAIR_GUIDE

# 金额或补差判断沿用完整协议。历史里的金额也可能是本轮“上限不变”的唯一依据。
_MONEY = re.compile(
    r"[元块圆￥¥]|人民币|价差|差价|补差|加钱|贵|溢价|加价|预算|差额|额外|加付|多[出付给花掏收加]|再[付掏出]|便宜.{0,5}才|封顶"
)

_QUANTITY = re.compile(r"\d+(?:\.\d+)?|[一二三四五六七八九十百千万零两]+(?=克|斤|毫|英寸|瓦|尼特|赫兹)")


def multiple_quantities(text):
    return len(_QUANTITY.findall(text)) >= 2


def full_context(shop):
    return not shop.compact_display or any(
        _MONEY.search(x) or multiple_quantities(x)
        for x in [shop.question, *[m["content"] for m in shop.context.history if m["role"] == "user"]]
    )


# 字段和枚举直接继承 Pydantic 定义，防止新增选项后两份协议各自演进。
def project(schema):
    if isinstance(schema, list):
        return [project(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    if "anyOf" in schema:
        kinds = [item for item in schema["anyOf"] if item.get("type") != "null"]
        if len(kinds) == 1:
            return project(kinds[0])
    return {
        k: project(v)
        for k, v in schema.items()
        if k
        not in {
            "default",
            "description",
            "additionalProperties",
            "minLength",
            "maxLength",
            "pattern",
            "minimum",
            "maximum",
        }
    }


SIMPLE = """只在用户要求决策时：
1. 有数值依据必须先写完整 plan，即使只比较一个属性。limits 只含硬门槛，分别填每项 matched。eligible_skus 是交集。
2. 空集只填 no_match=true，不推荐。唯一合格用排除另一款的字段决定。priorities 依次写全原偏好，前项相同才看后项。
3. 最后填 comparison，skus 保持原序。资料不足仅给一个 unknown，不填 plan 和 comparison。"""


def guidance(shop):
    return PAIR_GUIDE if full_context(shop) else SIMPLE


def display_schema(spec, pair, premium, question):
    fn = spec["function"]
    params = project(fn["parameters"])
    keys = params["properties"]
    if not pair:
        for name in ("plan", "comparison", "no_match"):
            del keys[name]
        params.pop("$defs", None)
    fn["description"] = (
        "仅展示候选，遵守原序或 ranked_skus。focus 用属性代码或 price、stock、brand。未知填 unknown，勿编实测。"
    )
    if pair:
        fn["description"] += " comparison 给首选 SKU、决定字段与方向。"
        keys["plan"]["description"] = "比较两款要做决定时，先拆解硬门槛、偏好、补差上限。"
        keys["no_match"]["description"] = "都不合格则为 true，省略 comparison"
        P = params["$defs"]["PairPlan"]["properties"]
        P["limits"]["description"] = "只填硬限制。没给门槛则 []。"
        P["priorities"]["description"] = "原始偏好，min 越小越好，max 越大越好"
        params["$defs"]["Cutoff"]["properties"]["op"]["enum"] = ["lt", "lte"]
        P["extra_yuan"]["description"] = "接受加价的条件。严格小于 lt，不超过 lte"
        P["eligible_skus"]["description"] = "符合所有条件的交集"
        params["$defs"]["Limit"]["properties"]["matched"]["description"] = "仅本条件合格的全部 SKU"
        if not premium:
            del P["extra_yuan"], P["premium_ok"], params["$defs"]["Cutoff"]
            keys["plan"]["description"] = "比较两款要做决定时，先拆解硬门槛和偏好。"
    keys["focus"]["description"] = "只用目录字段代码。未知项不填这里"
    keys["unknown"]["description"] = "缺少决定依据时，仅填一项，不推荐"
    if re.search(r"测量|测试|实测|测得|满载|跑分|性能|温度|噪[音声]|散热|功耗|分贝", question):
        keys["unknown"]["description"] += (
            "。目录无测试证据时，续航和游戏帧率各用专项，其余负载、温噪、跑分归实测性能。"
        )
    keys["explanation"]["description"] = "非比较建议，不写数值或交易结果"
    fn["parameters"] = params
    return spec


def model_view(shop, spec):
    if full_context(shop):
        return spec
    return display_schema(spec, len(shop.candidates) >= 2 and shop.search.limit >= 2, False, shop.question)
