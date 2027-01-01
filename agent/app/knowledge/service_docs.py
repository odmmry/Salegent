"""商城文档按用途组织。每份稿件是一条独立记录，案例和政策使用小段检索、整份回读。"""
from collections import Counter
from datetime import date
from hashlib import sha256
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.knowledge.document import Draft, split
from app.rag import retrieval

Kind = Literal["faq", "case", "policy", "table", "article"]
TYPES = {"faq":"常见问答", "case":"客服案例", "policy":"商城政策", "table":"规格表", "article":"参考文章"}
TOPICS = {"order":"下单", "payment":"支付", "shipping":"物流", "refund":"退换与退款",
          "product":"选购", "repair":"维修", "general":"其他"}
PUBLIC = ("faq", "policy")
CASE_FIELDS = ("问题", "原因", "排查", "处理")
SENSITIVE = re.compile(
    r"(?i)[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?:\d[ -]?){7,}|(?:订单号|交易号|流水号|姓名|电话|地址|密码|验证码|收件人|联系人)\s*[:：=]\s*\S+"
    r"|\b(?:ORD|PAY|TXN|REF)[-_][a-z0-9_-]+|\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b"
    r"|(?:Bearer\s+|sk-)[\w.-]{6,}"
)


class ServiceDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    kind: Kind
    key: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{1,47}$")
    topic: str
    title: str = Field(min_length=2, max_length=80)
    reviewed: str
    expires: str
    body: str = Field(min_length=1, max_length=20000)

    @property
    def slot(self):
        return f"service|{self.kind}|{self.key}"

    def digest(self):
        return sha256(self.model_dump_json().encode()).hexdigest()

    def check(self):
        if self.topic not in TOPICS:
            raise ValueError("请选择商城主题")
        if not all(re.fullmatch(r"\d{4}-\d\d-\d\d", d) for d in (self.reviewed,self.expires)):
            raise ValueError("日期格式应为年-月-日")
        if not date.fromisoformat(self.reviewed) <= date.today() < date.fromisoformat(self.expires):
            raise ValueError("请检查核对和失效日期")
        if SENSITIVE.search(self.title+"\n"+self.body+"\n"+self.key):
            raise ValueError("检测到可能的个人或交易信息，请先脱敏")
        if re.search(r"<[^>]+>|[\x00-\x08\x0b-\x1f]",self.body):
            raise ValueError("仅接受纯文本")
        service_blocks(self)


def _faq(draft):
    # 问题用于匹配，答案完整返回。超长问答要先按独立诉求编辑。
    if "\n" in draft.title or len(draft.body) > 180 or re.search(r"(?im)^\s*(?:Q|问)\s*[:：]",draft.body):
        raise ValueError("一份问答只填一个问题和一条不超过 180 字的完整回答")
    yield draft.title, draft.body


def _case(draft):
    fields = {}
    for line in draft.body.splitlines():
        if not line.strip():
            continue
        parts = re.split("[:：]", line, maxsplit=1)
        if len(parts) != 2:
            raise ValueError("请用冒号分隔案例字段和正文")
        label, text = (part.strip() for part in parts)
        if label not in CASE_FIELDS or label in fields or not text or len(text)>180:
            raise ValueError("案例请按问题、原因、排查、处理各填一行，每项最多 180 字")
        fields[label] = text
    for label in CASE_FIELDS:
        if label not in fields:
            raise ValueError("案例缺少"+label+"，尚未核实的内容请标为未知")
        yield label, fields[label]


def _table(draft):
    """简单 Markdown 表格每行保留标识列和完整表头。拒绝合并单元格或残缺行。"""
    rows = [[c.strip() for c in line.strip().removeprefix("|").removesuffix("|").split("|")]
            for line in draft.body.splitlines() if line.strip()]
    header = rows[0]
    if len(header)<2 or len(set(header)) != len(header) or not all(header):
        raise ValueError("需要至少两个不重复的列名")
    for i, row in enumerate(rows[1:]):
        if len(row)!=len(header) or not all(row):
            raise ValueError("每行需与表头对齐，请补全空值")
        if not i and all(re.fullmatch(r":?-{3,}:?", v) for v in row):
            continue
        yield row[0], "，".join(f"{k}为{v}" for k,v in zip(header,row))


def _policy(draft):
    if len(draft.body)>1200:
        raise ValueError("请将适用范围、规则及例外条件整理在同一份 1200 字以内的政策中")
    yield from split(draft)


def _article(draft):
    """按空行、标题和句子优先切分，只有内部参考文的超长连续文本使用重叠窗口。"""
    yield from split(draft, allow_windows=True)


STRATEGIES = {"case":_case, "policy":_policy, "faq":_faq, "table":_table, "article":_article}


def service_blocks(draft):
    blocks = list(dict.fromkeys(STRATEGIES[draft.kind](draft)))
    if not 1 <= len(blocks) <= 50 or any(not h or len(h)>80 or len(t)>180 for h,t in blocks):
        raise ValueError("请整理为 1 至 50 条有效记录，每条标题最多 80 字，正文最多 180 字")
    return blocks


def normalize_model_text(text: str) -> str:
    """BGE 可能将大写英文型号整词编码为 [UNK]。只归一化检索输入，保留原始展示文案。"""
    return text.lower()


def index_text(draft, heading, text):
    if isinstance(draft, Draft):
        return " ".join((draft.product,draft.release,heading,text))
    if draft.kind=="faq":
        return normalize_model_text(draft.title) if draft.topic == "product" else draft.title
    return " ".join(dict.fromkeys([draft.title,heading,text]))


def find(query, *, public=False, kind=None, topic=None, limit=3):
    """只检索生效版本。先对子块做原有双路召回，再按父记录去重，禁止跨库返回。"""
    from app.knowledge.store import connection, location
    from app.knowledge.snapshot import Supplement
    if not location().exists():
        return []
    kinds = PUBLIC if public else tuple(TYPES)
    if kind:
        if kind not in kinds:
            return []
        kinds = (kind,)
    with connection(location()) as db:
        rows = db.execute(f"""SELECT j.id, j.draft, c.*, v.embedding FROM heads h
            JOIN jobs j ON j.id=h.active JOIN chunks c ON j.id=c.job JOIN vectors v ON v.hash=c.hash
            WHERE j.status='published' AND json_extract(j.draft,'$.kind') IN ({','.join('?' for _ in kinds)})
            AND json_extract(j.draft,'$.expires')>? AND (? IS NULL OR json_extract(j.draft,'$.topic')=?)
            ORDER BY j.id,c.position""",(*kinds,date.today().isoformat(),topic,topic)).fetchall()
    if not rows:
        return []
    counts, vectors, entries = {}, {}, {}
    for row in rows:
        draft = ServiceDraft.model_validate_json(row["draft"])
        key = f"svc_{row['id']}_{row['position']}"
        counts[key] = Counter(retrieval.terms(index_text(draft,row["heading"],row["body"])))
        vectors[key] = row["hash"],row["embedding"]
        entries[key] = row,draft
    supplement = Supplement({}, {}, {}, counts,vectors,())
    keys = list(entries)
    if any(d.topic == "product" and d.kind == "faq" for _, d in entries.values()):
        query = normalize_model_text(query)
    ranking = retrieval.rank_candidates(query, keys, supplement)["hybrid"]
    hits, seen = [], set()
    for key in ranking:
        row,draft = entries[key]
        # 政策和案例回读父文档。表格和参考文按行或片段返回，避免吞掉同表的另一款型号。
        whole = draft.kind in ("case", "policy")
        if whole and row["id"] in seen:
            continue
        seen.add(row["id"])
        body = draft.body if whole else row["body"]
        hits.append(dict(id=key,kind=draft.kind,title=draft.title,topic=draft.topic,
                         heading=row["heading"],text=body,reviewed=draft.reviewed))
        if len(hits)>=limit:
            break
    return hits
