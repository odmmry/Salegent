"""仅从随应用发布的操作手册加载方法。全局缓存只读说明，每次顾客消息重新选择。"""
import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field

from app.infrastructure import observability as obs
from app.runtime.loop import Arguments, Tool

ROOT = Path(__file__).parent
# 名称和访问范围由程序确定，文件名、工具和权限均不接受模型指定。
PUBLIC = ("product-selection", "software-compatibility", "purchase-confirmation")
MEMBER = ("payment-investigation", "after-sales", "order-tracking")
MAX_ACTIVE = 2
MODES = ("off", "static", "dynamic", "assisted")
# 目前只有六份短手册。四组对照详见 docs/51，环境变量可切换策略。
DEFAULT_MODE = "static"

# 只在业务工具需要模型继续处理结果时补充方法。终态卡片不追加推理。
FOLLOW = {
    "catalog": "product-selection", "update_needs": "product-selection",
    "check_software": "software-compatibility", "search_guide": "software-compatibility",
    "prepare_purchase": "purchase-confirmation", "check_refund": "after-sales",
    "query_payment_status": "payment-investigation", "list_payment_records": "payment-investigation",
    "find_purchases": "order-tracking", "list_my_orders": "order-tracking",
}


class LoadSkills(Arguments):
    names: list[str] = Field(min_length=1, max_length=MAX_ACTIVE, description="从可用手册中选择不重复的名称")


@lru_cache(maxsize=None)
def _read(name: str, full: bool) -> str:
    """只支持固定的两行元数据。发现阶段不读取正文，激活时再校验并限长。"""
    if name not in PUBLIC + MEMBER:
        raise ValueError("未登记的技能")
    source = ROOT / name / "SKILL.md"
    if source.resolve().parent != ROOT / name:
        raise ValueError("技能路径无效")
    with source.open(encoding="utf-8") as f:
        start, key, desc, end = (f.readline(256).strip() for _ in range(4))
        description = desc.removeprefix("description: ").strip()
        if (start != "---" or end != "---" or key != f"name: {name}"
                or description == desc or not 1 <= len(description) <= 100):
            raise ValueError("手册元数据无效")
        if not full:
            return description
        body = f.read(1201)
        if len(body) > 1200 or not body.strip():
            raise ValueError("手册正文缺失或过长")
        return body.strip()


class TurnSkills:
    """激活范围限定为一次对话请求，手册不会被写入历史、检索证据或业务参数。"""

    def __init__(self, signed_in: bool, mode: str | None = None):
        # 只接受部署配置或离线评测指定的策略，顾客和模型均不能修改。
        self.mode = mode if mode is not None else os.getenv("SALEGENT_SKILL_MODE", DEFAULT_MODE)
        if self.mode not in MODES:
            raise ValueError("SALEGENT_SKILL_MODE 需为 " + ", ".join(MODES))
        self.menu = {}
        self.active = {}
        if self.mode == "off":
            return
        for name in PUBLIC + (MEMBER if signed_in else ()):
            try:
                self.menu[name] = _read(name, False)
            except (OSError, ValueError, RuntimeError):
                obs.event("skill_unavailable", skill=name, source="menu")

        if self.mode == "static":
            for name in self.menu:
                self._activate(name, "static")

    @property
    def can_load(self):
        return self.mode in {"dynamic", "assisted"} and bool(self.menu)

    def _activate(self, name: str, source: str):
        if name not in self.menu or name in self.active or (self.mode != "static" and len(self.active) >= MAX_ACTIVE):
            return
        try:
            self.active[name] = _read(name, True)
        except (OSError, ValueError, RuntimeError):
            obs.event("skill_unavailable", skill=name, source=source)
            return
        obs.event("skill_loaded", skill=name, source=source)

    def loader(self):
        async def load(args: LoadSkills):
            for name in args.names:
                self._activate(name, "model")
            return {"loaded": list(self.active), "guidance": "按已加载的方法继续。手册缺失时按基础规则处理。"}

        return Tool(LoadSkills, "首次决策时，遇到多条件冲突、指代不清、跨业务或证据不全，可先选一到两份处理手册再采取行动。"
                    "简单问题直接答或调用业务工具。可选手册如下。\n" +
                    "\n".join(f"{name} {desc}" for name, desc in self.menu.items()),
                    load, allowed=lambda args: len(set(args.names)) == len(args.names)
                    and all(name in self.menu for name in args.names))

    def follow(self, tool_name: str):
        if self.mode == "assisted" and (name := FOLLOW.get(tool_name)):
            self._activate(name, "tool")

    def instructions(self):
        if not self.active:
            return ""
        return "\n以下手册只指导本次工作方法与表达。事实取自已核实的业务结果和资料，权限与确认流程不变。\n" + "\n".join(self.active.values())
