"""从对话解析核对主题，按机型和适用范围约束引用。模型负责追问与解释，数字只由来源记录渲染。"""
import asyncio
import re
from typing import Literal

import httpx

from app.runtime.loop import Arguments, Tool
from app.rag.guide_scope import mentioned
from app.infrastructure.service_urls import KNOWLEDGE_URL


class ResearchRequest(Arguments):
    topic: Literal["battery", "cyberpunk", "pharaoh", "course", "unknown"]


def topics(text):
    return [key for key, pattern in {
        "battery":r"续航|电池|上网.*小时|能用多久",
        "cyberpunk":r"赛博朋克|2077|cyberpunk",
        "pharaoh":r"法老|pharaoh",
        "course":r"石家庄学院|培养方案",
    }.items() if re.search(pattern, text, re.I)]


class Research:
    def __init__(self, question, history, page):
        self.question = question
        self.page = (page.sku or "") if page else ""
        self.current = topics(question)
        self.enabled = bool(self.current or re.search("帧率|多少帧|游戏实测|游戏性能",question))
        # 软件负载需按版本查厂商文档，网页浏览基准不回答应用运行时长。
        if mentioned(question) and self.current == ["battery"]:
            self.enabled = False
        self.online = bool(re.search("联网|最新|官网|上网查|核实|重新查", question))
        self.requested = set()
        self.cited = []
        self.notes = []
        self.previous = ""
        for entry in reversed(history):
            if entry["role"] == "user" and re.search("电脑|笔记本|mac|air|M[1-9]|天选|惠普|显卡|联想|戴尔",entry["content"],re.I):
                self.previous = entry["content"]
                break

    def tool(self):
        return Tool(ResearchRequest, "核对实际续航 battery、赛博朋克2077 cyberpunk、全面战争法老 pharaoh、培养方案 course。其他游戏用 unknown。只访问登记来源。", self.lookup,
                    available=lambda: not self.requested or bool(set(self.current)-self.requested),
                    repeat_hint=lambda _: "已经返回本次核查资料。只解释适用范围或缺口，不重复查询。")

    def scope(self, key):
        q = self.question
        if key == "unknown" or key not in self.current:
            return [], "没有该主题的对应测试，不能推测实测数值。"
        if key == "course":
            if "石家庄学院" not in q or re.search(r"20(?!25)\d\d|计算机|土木|电气|软件工程",q) or "机械" not in q:
                return [], "只登记了石家庄学院机械设计制造及其自动化专业 2025 版，不能跨学校、专业或年级推断。"
            return [key], ""
        if key == "battery" and re.search(r"编译|渲染|剪辑|满载|游戏|打游|建模|高负载|跑模型|玩.{0,10}时", q):
            return [], "暂无该工作负载的续航实测，不得用网页或视频时长推断。"
        if not re.search(r"mac|air|M[1-9]|天选|惠普|联想|戴尔|华硕|显卡|windows|笔记本|电脑", q,re.I):
            q = self.previous + " " + q
        if not re.search(r"air|mac|M[1-9]|笔记本|电脑|显卡|pro", q,re.I) and self.page in {"SP-AIR13-1","SP-AIR13-2","SP-AIR13-3"}:
            q += " Air M4 13 " + ("512GB" if self.page != "SP-AIR13-1" else "")
        if not (re.search("air",q,re.I) and re.search("M4",q,re.I) and re.search(r"(?<!\d)13(?!\d)",q)) or re.search(
                r"天选|惠普|联想|戴尔|华硕|Windows|M[12356789]|\bPro\b|15\s*(英寸|寸|吋)|RTX|4090",q,re.I):
            return [], "缺少匹配的具体机型和测试条件。实测仅覆盖 13 英寸 MacBook Air M4 基础款，不可套用到其他机器。"
        other = re.search(r"512|1\s*T|24\s*G|32\s*G|10\s*(核|core).{0,5}(GPU|显卡)|高配|顶配",q,re.I)
        if other:
            return (["vendor"] if key == "battery" else []), "该配置没有对应实测，不能套用基础款的数据。"
        return (["battery","vendor"] if key == "battery" else [key]), ""

    async def lookup(self, args):
        self.requested.add(args.topic)
        keys, reason = self.scope(args.topic)
        if reason:
            self.notes.append(reason)
        async with httpx.AsyncClient(base_url=KNOWLEDGE_URL,timeout=9,trust_env=False) as client:
            async def read(key):
                try:
                    res = await client.post("/internal/v1/research",json=dict(topic=key,online=self.online))
                    res.raise_for_status()
                    data = res.json()
                    if data["fact"]:
                        if data["fact"] not in self.cited:
                            self.cited.append(data["fact"])
                        if self.online and not data["checked_online"]:
                            self.notes.append(data["fact"]["title"] + "本次未能联网更新，引用的是上次核对记录。")
                    else:
                        self.notes.append("来源变动或资料尚未通过复核，暂不引用。")
                except (KeyError, ValueError, TypeError, httpx.HTTPError):
                    self.notes.append("暂时无法访问核验服务，不能推断数据。")
            await asyncio.gather(*(read(key) for key in keys))
        return dict(evidence=[x["text"] for x in self.cited],limits=self.notes,
                    guidance="根据数据对问题给出简短定性建议，不复述数字，不提系统或展示过程。不要保证其他场景。无证据就明确说明。")

    def validate(self,text):
        if not self.requested and self.enabled and self.current and not re.search("推荐|选一|挑选",self.question):
            return "请先用 research 核对本次需要的资料，无法匹配时再说明缺口。"
        if self.enabled and re.search(r"\d+(?:\.\d+)?\s*(?:帧|fps|小时|分钟|h\b)|\d+:\d+|保证流畅|肯定能跑",text,re.I):
            return "请用定性语言解释，不复述具体帧率或时长。仅在有对应实测时系统会附上数据。"

    def attach(self,result):
        if not self.requested:
            return
        if result["stop_reason"] in {"repeat","unverified","limit"} and (self.cited or self.notes):
            result["answer"] = ""
            result["stop_reason"] = "answered" if self.cited else "clarify"
        if self.cited:
            result.setdefault("evidence",[]).extend(self.cited)
        extra = [f["text"] for f in sorted(self.cited,key=lambda f:f["id"])]
        if self.notes and (self.cited or not result["answer"]):
            extra.extend(dict.fromkeys(self.notes))
        if extra:
            result["answer"] = "\n".join(filter(None, [result["answer"],*extra]))
