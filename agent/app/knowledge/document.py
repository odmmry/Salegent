"""文档边界、来源和分块。只解析员工提交的文本，不请求外部 URL。"""
from datetime import date
from hashlib import sha256
import json
import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from app.rag.guide_index import SOURCES, PLATFORMS, DOCS
from app.rag.guide_policy import TOPICS, CONCEPTS
from app.rag.guide_scope import ENGINE_NAMES, versions


class GuideMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    product: str
    release: str = Field(min_length=1, max_length=16)
    platform: Literal["all", "windows", "mac", "linux"]
    topic: str
    title: str = Field(min_length=2, max_length=80)
    url: str = Field(max_length=1024)
    reviewed: str
    expires: str

    @property
    def slot(self):
        return "|".join([self.product, self.release.casefold(), self.platform, self.topic])

    def check(self):
        if self.product not in SOURCES or self.topic not in CONCEPTS:
            raise ValueError("未知产品或主题")
        url = urlsplit(self.url)
        if (url.scheme != "https" or url.netloc != SOURCES[self.product] or not url.path.startswith("/")
                or any(c.isspace() or c == chr(92) for c in self.url)):
            raise ValueError("请使用对应厂商的 HTTPS 原文链接")
        if (not re.fullmatch(r"(?i)r?\d+(?:\.\d+)*[ab]?", self.release)
                or versions(f"{self.product} {self.release}") != {self.release.casefold()}):
            raise ValueError("版本格式不受支持，请填写完整版本")
        if self.product.casefold() in ENGINE_NAMES:
            if self.platform == "all" and not (self.product == "Unity" and self.topic in {"ram", "storage"}):
                raise ValueError("引擎资料需标明开发平台")
        elif self.platform != "all":
            raise ValueError("该产品暂只支持通用资料，请在正文写清适用环境")
        for day in (self.expires, self.reviewed):
            if not re.fullmatch(r"\d{4}-\d\d-\d\d", day):
                raise ValueError("日期格式应为年-月-日")
        if not date.fromisoformat(self.reviewed) <= date.today() < date.fromisoformat(self.expires):
            raise ValueError("核对日期不能晚于今天，失效日期必须在今天之后")
        # 受控购物筛选条件与内置段落成对维护，不能仅以新文案改写交易依据。
        if any(d["product"] == self.product and d["release"].casefold() == self.release.casefold()
               and (self.platform == "all" or PLATFORMS[k] in {"all", self.platform})
               and self.topic in TOPICS[k] for k,d in DOCS.items()):
            raise ValueError("该范围已有内置依据，请连同对应的选购规则一起维护")


class Draft(GuideMetadata):
    body: str = Field(min_length=1, max_length=20000)

    def digest(self):
        return sha256(json.dumps(self.model_dump(exclude_none=True), ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def split(draft, *, allow_windows=False):
    """优先保留小节，再按段落和完整句子拆分。拒绝会切断数值、表格或前提条件的强制截断。"""
    heading = draft.title
    blocks = []
    buffer = ""
    for line in [*draft.body.splitlines(), "# END"]:
        line = line.strip()
        title = re.match(r"^#{1,6}\s+(.+)$", line)
        if title or not line:
            if buffer:
                blocks.append((heading, buffer))
                buffer = ""
            if title:
                heading = title[1].strip()
                if len(heading) > 80:
                    raise ValueError("小节标题过长，请缩短至 80 字以内")
            continue
        if re.search(r"^(?:```|~~~|\|)|<[^>]+>|[\x00-\x08\x0b-\x1f]", line):
            raise ValueError("请先将表格、代码或 HTML 整理为可独立核对的纯文本")
        for sentence in re.split(r"(?<=[。！？])", line):
            if not sentence:
                continue
            if len(sentence) > 180 and allow_windows:
                if buffer:
                    blocks.append((heading, buffer))
                    buffer = ""
                for start in range(0, len(sentence), 150):
                    blocks.append((heading, sentence[start:start+180]))
                    if start + 180 >= len(sentence):
                        break
                continue
            if len(sentence) > 180:
                raise ValueError("存在超过 180 字的长句，请先按完整语义拆开")
            if buffer and len(buffer) + len(sentence) + 1 > 180:
                blocks.append((heading, buffer))
                buffer = ""
            buffer = (buffer + " " + sentence).strip()
    result = list(dict.fromkeys(blocks))
    if not 1 <= len(result) <= 50:
        raise ValueError("每份资料需包含 1 到 50 个有效段落")
    return result
