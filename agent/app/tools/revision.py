"""只在登录顾客提出要求后核对或修订本人方案。写入仍走已绑定的快照确认接口。"""

import re
from copy import deepcopy
from typing import Literal

from pydantic import Field

from app.memory import saved_plan
from app.runtime.loop import Arguments, Stop, Tool
from app.shopping.attributes import SchemaRequest, valid
from app.tools import display
from app.tools.memory import RankingProbe, refuses_read, unique_choice


class Revision(Arguments):
    reference: str = Field(
        min_length=1, max_length=220, description="逐字摘录本轮用户的方案请求或追问答复，含要改的数值"
    )
    budget_yuan: int | None = Field(
        None, ge=0, le=1000000, description="本人明确给出的新上限。核查时未知就省略"
    )
    field: str | None = Field(
        None, max_length=64, description="改一条属性门槛时填原话里的属性中文名或字段 ID"
    )
    operator: Literal["lte", "gte", "lt", "gt", "eq"] | None = None
    value: int | float | None = None
    require_budget: bool = Field(False, description="用户要求核对预算完整性，若缺上限先追问")
    preview_save: bool = Field(False, description="明确要求长期改正或补存。仅当条件有变化时出确认卡")
    recommend: bool = Field(True, description="顾客还要求看首选。只修改时为 false")


def may_save(text):
    if re.search(
        r"(?:无需|不想|别|不必|不要|不需要|不用|禁止|暂不|先不)(?:再|给我|帮我)?(?:存|记|保|改|动|写|覆|更)|临时|仅这次|只这次|这次用用",
        text,
    ):
        return False
    return bool(
        re.search(
            r"保存|改正|纠正|修改|改掉|更正|存好|存下|存上|存回|记住|补齐|补全|长期|以后|覆盖|更新|改成|改为|修正|写回",
            text,
        )
    )


def exact_number(text, value):
    """只接受本轮明确给出的数值。暂不支持含糊估计和口语缩写。"""
    text = re.sub(r"(?<=\d)[,，](?=\d{3}(?!\d))", "", text)
    return bool(re.search(rf"(?<![0-9A-Za-z.]){re.escape(str(value))}(?![0-9]|\.\d)", text))


def uncertain_cap(text, value):
    if re.search(
        rf"(?:不是|不要|非|别用|并非|原来是)\s*{value}(?!\d)|(?<!\d){value}\s*(?:[万千百]|[A-Za-z%]|毫米|厘米|小时|升|公斤|分贝|瓦|克|张|分钟|页)",
        text,
        re.IGNORECASE,
    ) or re.search(r"(?:预算|限价|金额)[^，。;；]{0,8}(?:不变|照旧|别动|不改|不用改|沿用原)", text):
        return True
    if unknown_amount(text):
        return True
    if not exact_number(text, value):
        return bool(re.search(r"改成|改为|预算变了|上限改|新预算", text))
    return bool(
        re.search(
            rf"(?:原来|之前|旧预算|上次|刚说)[^。；，,]{{0,6}}{value}(?!\d)|(?<!\d){value}(?:元|块钱|块)?(?:不对|不合适|错了|太贵|太高|太低)",
            text,
        )
    )


def unknown_amount(text):
    return bool(
        re.search(
            r"没想好|没定|不确定.{0,4}(?:多少|金额|上限|预算)|还没决定|没决定|待定|暂不确定|再想想|还不清楚",
            text,
        )
    )


def other_subject(q):
    return bool(
        re.search(
            r"(?:给|替|帮|为)(?:我|我的|家里|我的家里)?(?:他|她|别人|家人|同事|朋友|室友|老公|老婆|妻子|丈夫|父母|母亲|父亲|家里人|孩子|儿子|女儿|同学|亲戚|[爸妈爷奶哥弟姐妹叔姨舅姑嫂侄])|"
            r"(?:弟弟|妹妹|姐姐|哥哥|爸爸|妈妈|父母|同事|朋友|室友|家人|别人|小孩|孩子)(?:的|要|想|预算|那|用)",
            q,
        )
    )


def auth_text(text):
    if re.search("收货地址|配送地址|发货|支付密码|订单|发票|退款|手机号|电话号码|改名|昵称|邮寄地址", text):
        return False
    return bool(
        re.search(
            r"存档|保存|存了|存着|存下|存的|存过|档案|已存|选购方案|旧方案|长期方案|(?:看到|查看|看看|核对|查询|查一下)(?:了|我的|这份|一下)?方案|长期偏好|历史偏好|老规矩|"
            r"(?:账号|之前|以前|原来|原先|上次|上回|我的|这套|那个|这个|那套|原)[^。！？]{0,14}(?:条件|方案|偏好|记录|配置|要求)|"
            r"(?:方案|偏好|上次|之前)[^。！？]{0,10}(?:记错|核对|改|预算|选|没存全|找回|存全)|记错.{0,4}(?:预算|上限|条件)",
            text,
        )
    )


def needs_cap(q):
    return bool(
        re.search("预算|上限|多少钱|金额|价位|限价", q)
        and not re.search("不限预算|预算不限|不设上限|不考虑预算|预算不限制", q)
    )


def unlimited(q):
    return bool(
        re.search(
            r"不限预算|预算不限|没有上限|不设(?:预算)?上限|不考虑预算|预算不限制|不限价|不设预算|不限制预算|不需要预算|暂不设上限",
            q,
        )
    )


def wants_new_cap(q):
    return bool(
        re.search(
            r"(?:改|调整|纠正|修改|换|更新)[^，。！？]{0,18}预算|预算[^，。！？]{0,6}(?:错了|不对|记错|要改|有误|变了|改一下|不合适)",
            q,
        )
    )


def ask(memory, plan, save, select):
    memory.shop.context.pending_plan = {"version": plan["version"], "save": save, "select": select}
    memory.record("apply", "missing")
    if memory.shop.check_missing:
        if "budget_yuan" not in plan["conditions"]:
            memory.card = {
                "operation": "view",
                "version": plan["version"],
                "conditions": plan["conditions"],
            }
            return Stop(
                "clarify",
                "这份存档里没有预算上限。你的上限是多少元，还是不设上限？其他条件会保留。若希望长期补存，请一并说明。",
            )
        return Stop("clarify", "新预算的上限是多少元？确认前保留原方案，其他条件和排序不变。")
    return Stop("clarify", "请确认这次的预算上限是多少元？我会保留原来的其他要求和排序，确认前不改动存档。")


class RevisePlan:
    def __init__(self, memory):
        self.m = memory
        self.shop = memory.shop

    def attach(self):
        shop = self.shop
        shop.tools["revise_plan"] = Tool(
            Revision,
            "核验本人保存过的方案是否缺项、补齐或纠正预算/数值门槛，保留未提及的条件。可同时选出一款、预览保存，缺预算时会追问。",
            self.execute,
            repair_args=True,
            available=lambda: (
                not (
                    shop.candidates
                    or self.m.card
                    or shop.action
                    or shop.failed_constraints
                    or shop.locked_needs
                )
            ),
        )
        shop.prompt += (
            "本人存档有错误、要核对是否存全或补充缺项优先 revise_plan，原话用本轮完整句子。"
            "需要核对预算设 require_budget；纠错或补存设 preview_save，可直接给中文属性和新门槛。"
            "追问后补金额用同一工具。不可猜旧值或给他人套用。仅沿用完整存档用 recommend_saved。"
            "分人选购临时改排序用 plan_picks 的 resume 并只填变更，保留预算。申请长期保存本人任务用 selection_memory(save)。"
        )

    async def execute(self, args):
        shop = self.shop
        ctx = shop.context
        q = shop.question
        ref = args.reference.strip()
        pending = ctx.pending_plan
        if other_subject(q) or re.search("收货地址|发货地址|电话号码|联系方式|退款|发票|订单号", q):
            ctx.pending_plan = {}
            return Stop("clarify", "这项要求不能套用本人的选购方案，请先确认要处理哪件事。")
        if (
            not ref
            or ref not in q
            or refuses_read(q)
            or not auth_text(q)
            and not (shop.check_missing and pending and unlimited(q))
            and not (pending and args.budget_yuan is not None and exact_number(q, args.budget_yuan))
        ):
            return Stop("clarify", "请确认本次是否要读取本人的已存方案。")
        if ctx.recipients or re.search("给别人|帮别人|给我妈|给妈妈|给我爸|给朋友|给家人", q):
            return Stop("clarify", "多人的选购请先分开处理。要单独保存本人的条件，请指定本人。")
        if args.budget_yuan is not None and uncertain_cap(q, args.budget_yuan):
            return Stop("clarify", "请单独确认新的预算金额（元），原条件不变。")
        plan = await self.m.load()
        if not plan:
            ctx.pending_plan = {}
            return Stop("clarify", "没有可用的存档。你想买哪个品类，预算和最重要的条件是什么？")
        if pending and pending["version"] != plan["version"]:
            ctx.pending_plan = {}
            return Stop("clarify", "等待回复期间存档已变化，请查看最新方案后重新确认。")
        old = plan["conditions"]
        if not old.get("category"):
            return Stop("clarify", "存档里没有品类。要为哪类商品补条件？")
        if (
            args.budget_yuan is not None
            and any(t is not None for t in (args.field, args.operator, args.value))
            and args.value == args.budget_yuan
            and q.count(str(args.budget_yuan)) < 2
        ):
            return Stop("clarify", "请分别说明预算和商品属性的限制。")
        save = (args.preview_save and may_save(q)) or (
            pending.get("save") and not re.search(r"不存|不要|暂不|别存|只看|临时|不用|不改", q)
        )
        select = args.recommend or pending.get("select")
        cap = args.budget_yuan
        if cap is not None and (not exact_number(q, cap) or uncertain_cap(q, cap)):
            return ask(self.m, plan, bool(save), bool(select))
        checking = shop.check_missing and not unlimited(q)
        if (
            cap is None
            and not (shop.check_missing and unlimited(q))
            and (
                pending
                or (
                    "budget_yuan" not in old
                    and (args.require_budget or needs_cap(q) or checking and bool(old.get("preferences")))
                )
                or checking
                and wants_new_cap(q)
            )
        ):
            return ask(self.m, plan, bool(save), bool(select))
        if shop.check_missing and pending and unlimited(q) and "budget_yuan" in old:
            ctx.pending_plan = {}
            return Stop("clarify", "原方案有预算。请明确是本次取消上限，还是希望更改存档。")
        proposed = deepcopy(old)
        if cap is not None:
            proposed["budget_yuan"] = cap
        if any(x is not None for x in (args.field, args.operator, args.value)):
            schema = await shop.attributes.describe(SchemaRequest(category=old["category"]))
            if not isinstance(schema, dict):
                return schema
            field = next((x for x in schema["fields"] if args.field in (x["key"], x["label"])), None)
            if not field or not args.operator or args.value is None:
                return Stop("clarify", "请确认要改的是哪项规格、上限还是下限，以及新的数值。")
            new = {"field": field["key"], "operator": args.operator, "value": args.value}
            if (
                not valid(field, new)
                or not exact_number(q, args.value)
                or not any(n in q for n in (field["label"], field["key"]))
            ):
                return Stop("clarify", "请用商品目录中的属性名和单位明确新的门槛。")
            filters = proposed.setdefault("filters", [])
            # 只改同方向界限，不能因修改一个上限把另一下限一起删掉。
            family = next(f for f in ({"gte", "gt"}, {"lte", "lt"}, {"eq"}) if args.operator in f)
            prior = [
                k for k, f in enumerate(filters) if f["field"] == new["field"] and f["operator"] in family
            ]
            if len(prior) > 1 or len(filters) >= 12 and not prior:
                return Stop("clarify", "该字段的原要求需要先核对，请查看存档。")
            if prior:
                filters[prior[0]] = new
            else:
                filters.append(new)
        changed = [k for k in proposed if proposed[k] != old.get(k)]
        if not changed and re.search("记错|有误|错了|不对|纠正|改错", q):
            return Stop("clarify", "我还没有识别到新的有效条件。请确认要更正哪一项和具体数值。")
        if not proposed.get("preferences") and select:
            return Stop("clarify", "已有筛选条件，但没有排序偏好。满足条件后，你最在意哪项指标？")
        outcome = ""
        if select:
            # 先在独立上下文试算，错误和并列不能破坏上一份可用条件。
            trial = type(shop)(shop.client, shop.signed_in, None, [])
            trial.read = shop.read
            trial.attributes.schemas = shop.attributes.schemas
            trial.question = q
            saved_plan.restore(trial.context, proposed)
            result = await trial.catalog(
                RankingProbe(
                    display_limit=2,
                    diversity="none",
                    preferences=proposed["preferences"],
                    rank_quote=q[:150],
                )
            )
            if not isinstance(result, dict):
                return result
            selected = await unique_choice(trial, proposed)
            if not isinstance(selected, Stop) or selected.reason != "answered":
                return selected
            if saved_plan.extract(trial.context) != proposed:
                return Stop("clarify", "未能完整核对方案，暂不替换。")
            outcome = selected.answer + "\n"
            shop.search, shop.cards, shop.models, shop.ranking = (
                trial.search,
                trial.cards,
                trial.models,
                trial.ranking,
            )
        ctx.clear_selection_artifacts()
        saved_plan.restore(ctx, proposed)
        if select:
            display.remember_cards(shop, [])
        shop.recent = ctx.recent.copy()
        if shop.check_missing and pending and may_save(q):
            save = True
        operation = "save" if save and changed else "apply"
        self.m.card = {
            "operation": operation,
            "version": plan["version"],
            "conditions": old if operation == "save" else proposed,
            "changed": changed,
        }
        self.m.record(operation, "preview" if operation == "save" else "applied")
        if operation == "save":
            return Stop("preview", outcome + "请核对原方案和本次修改。点击确认后才会替换账号中的方案。")
        if (
            shop.check_missing
            and changed
            and pending
            and "budget_yuan" not in old
            and not re.search("不要|别存|不存|临时|本次|这次", q)
        ):
            return Stop(
                "answered",
                outcome
                + "已补入本次预算，账号中的方案还没有上限。如果下次也按这个上限选，可以申请保存，确认后才生效。",
            )
        return Stop(
            "answered",
            outcome + ("仅本次调整，存档未改动。" if changed else "已按原条件核对，未改动存档。"),
        )
