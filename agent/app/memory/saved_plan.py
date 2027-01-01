"""顾客显式保存的一份选购方案。与登录令牌绑定的聊天分离，跨登录仅复用筛选条件。"""
import json
from secrets import token_urlsafe
import time

from app.session.store import StaleSession
from app.shopping.schemas import Needs
from app.memory.legacy_selection import upgrade


INCOMPLETE = "还有无法存入方案的必要条件。请先将它们改成可核对的筛选项，或明确取消这些要求。当前条件未保存。"


def incomplete(context):
    # 不把顾客自由文本写入账号，也不能用一个缺少硬要求的快照让顾客确认。
    return bool((context.requirements.get("must") or "").strip())


def extract(context):
    """白名单排除自由文本、旧报价、商品、订单和工单。软件名称与版本保留供顾客核对。"""
    fields = {"brand", "preferences", "filters", "priority", "software", "also_required"}
    data = {key:v for key,v in context.requirements.items() if key in fields and v}
    if context.budget is not None:
        data["budget_yuan"] = context.budget
    if context.category:
        data["category"] = context.category
    normalized = Needs.model_validate(data).model_dump(exclude_none=True, exclude_defaults=True, mode="json")
    if context.excluded_skus:
        normalized["excluded_skus"] = context.excluded_skus.copy()
    return normalized


def update(sessions, owner, *, operation="get", version=None, conditions=None):
    """同一账号跨浏览器更新时比较旧版本。删除或到期后不再允许用先前版本恢复。"""
    now = int(time.time())
    with sessions.connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS plans (
            owner TEXT PRIMARY KEY, version TEXT NOT NULL, expires INTEGER NOT NULL, conditions TEXT NOT NULL)""")
        db.execute("DELETE FROM plans WHERE expires<=?", (now,))
        row = db.execute("SELECT version, expires, conditions FROM plans WHERE owner=?", (owner,)).fetchone()
        if operation != "get" and version != (row[0] if row else None):
            raise StaleSession
        if operation == "delete":
            db.execute("DELETE FROM plans WHERE owner=?", (owner,))
            return None
        if operation == "save":
            if not conditions:
                raise ValueError("请先设置选购条件")
            row = (token_urlsafe(18), now+30*86400, json.dumps(conditions, ensure_ascii=False))
            db.execute("INSERT OR REPLACE INTO plans VALUES(?,?,?,?)", (owner,*row))
        if row:
            return dict(version=row[0], expires=row[1], conditions=upgrade(json.loads(row[2])))
        return None


def restore(context, conditions):
    """复制已确认的选购约束。当前会话可以独立修改，不回写保存的方案。"""
    fields = upgrade(conditions)
    context.excluded_skus = list(fields.pop("excluded_skus", []))
    context.category = fields.pop("category", None)
    context.budget = fields.pop("budget_yuan", None)
    context.requirements = fields
