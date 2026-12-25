"""用资料的适用主题做覆盖重排和引用复核。主题来自顾客原话，改写失败不能取消已识别的要求。"""
from dataclasses import dataclass, field
import json
import re
import unicodedata

from app.rag.guide_index import DOCS, ROOT

# 词表按概念复用，产品、版本和可用证据由资料元数据决定。
CONCEPTS = {
    "ram": ("运行内存", "运行内存|内存条?|运存|(?<![a-z])ram(?![a-z])"),
    "vram": ("显存", "显存|显卡带宽|显卡内存|vram|显存带宽|图形内存"),
    "graphics": ("显卡", "显卡|图形适配器|gpu|directx|游戏卡"),
    "certification": ("显卡认证", "认证|驱动程序|显卡驱动"),
    "storage": ("安装空间", "硬盘|磁盘|盘位|安装包|存储空间|安装空间|[cdef]盘"),
    "cpu": ("处理器", "处理器|cpu|主频|核心数|核数|几核|ghz"),
    "os": ("操作系统", "sonoma|ventura|big sur|macos *(?:版本|最低|至少|要求|[0-9])|系统最低|ubuntu *(?:版本|最低)|操作系统|系统版本|系统位数|微软系统|win(?:dows)? *(?:10|11|的?版本)|(?:32|64|多少|几) *位"),
    "sheet": ("电子表格", "表格|电子表单|excel|office"),
    "vm": ("虚拟化", "虚拟机|虚拟化|虚拟环境|云桌面|parallels|vmware"),
    "native": ("本机原生", "原生(?:建模|装|运行|安装|跑|使用|客户端)|本机原生|(?:苹果|mac(?:book|os)?).{0,12}直接(?:画|建模|运行|装|使用|改)"),
    "viewer": ("看图", "edrawings|看图|浏览图纸"),
    "composer": ("Composer", "composer"),
    "architecture": ("处理器架构", "intel *mac|英特尔.*苹果|mac.*英特尔|intel.*macbook"),
    "java": ("Java 环境", "java(?!script)|jre|corretto"),
    "realtime": ("实时控制", "desktop[ -]*real[ -]*time|实时控制"),
    "polyspace": ("Polyspace", "polyspace|bug finder|code prover|代码验证"),
    "battery": ("续航", "续航|电池能用"),
    "license": ("售价与许可费用", "许可费用|授权费用|许可.*多少钱|年费|订阅费"),
    "benchmark": ("性能实测", "帧率|跑分|几秒|多少秒|加载时间|渲染时长"),
    "noise": ("噪声", "噪声|噪音|分贝"),
    "extension": ("未收录的扩展", "插件|工具箱|扩展|加载项|add[- ]?in"),
    "lumen": ("Lumen 光照", "lumen|megalights|硬件光追|软件光追"),
    "nanite": ("Nanite 虚拟几何", "nanite|虚拟阴影贴图"),
    "tsr": ("时间超分辨率", "tsr|时间超分辨率"),
    "ide": ("开发工具", "visual studio|vs *code|rider|xcode|开发工具"),
    "compile": ("源码编译", "本地编译|编译引擎|编译源码|源码编译"),
    "runtime": ("安装依赖", "运行库|redist|运行时依赖"),
    "bake": ("光照烘焙", "烘焙|lightmap"),
    "rosetta": ("Rosetta", "rosetta"),
    "wayland": ("Wayland", "wayland"),
    "vulkan": ("Vulkan", "vulkan"),
    "vm_ram": ("虚拟机内存", None),
    "vm_graphics": ("虚拟机图形加速", None),
}
PATTERNS = {k: re.compile(expr) for k, (_, expr) in CONCEPTS.items() if expr}
TOPICS = {k: frozenset(v) for k,v in json.loads(
    (ROOT/"samples/software-guides-v1/topics.json").read_text(encoding="utf-8")).items()}
if TOPICS.keys() != DOCS.keys() or any(not tags or not tags <= CONCEPTS.keys() for tags in TOPICS.values()):
    raise ValueError("请为每个厂商段落核对主题标签")


def labels(topics):
    return [CONCEPTS[k][0] for k in sorted(topics)]


def topics_in(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    # 排除顾客明确说不问的对象。显卡内存是一个名词，不能再拆出主机内存。
    text = re.sub(r"(?:不是问|不问|不用管|不考虑)(?:这|那个)?[^，,。；;？?、]{1,14}?(?=[，,。；;？?、]|$)", " ", text)
    text = re.sub("显卡内存|图形内存", "显存", text)
    found = {k for k, pattern in PATTERNS.items() if pattern.search(text)}
    if "bake" in found:
        found = found - {"graphics", "cpu"}
    if found & {"realtime", "polyspace", "composer"}:
        found.discard("extension")
    if "certification" in found and re.search("只(?:看|知道|凭).{0,5}显存", text):
        found.discard("vram")
    if "vram" in found or "certification" in found:
        found.discard("graphics")
    if "vm" in found:
        if "graphics" in found:
            found.remove("graphics")
            found.add("vm_graphics")
        if "ram" in found:
            found.add("vm_ram")
            if not re.search("均衡配置|桌面端|windows.{0,8}(?:建议|配置|内存)|实体机", text):
                found.remove("ram")
    # 平台只是限定词时不额外要求一个原生安装结论。
    if found & {"java", "realtime", "polyspace", "extension"}:
        found.discard("native")
    if not found and re.search("苹果|mac(?:book|os)?|apple silicon|m[1-9] *(?:芯片|笔记本)", text):
        found.add("native")
    return frozenset(found)


@dataclass(frozen=True)
class Focus:
    required: frozenset[str]
    open_question: bool = False
    topics: dict = field(default_factory=lambda: TOPICS, compare=False, repr=False)

    @classmethod
    def from_question(cls, question):
        # 有独立问句尚未识别时，不把词表命中的部分误当作用户的全部要求。
        clauses = [c for c in re.split(r"[，,。；;？?！!]|另外|同时|以及", question) if c.strip()]
        unresolved = any(not topics_in(c) and re.search("如何|多少|怎么|能否|是否|可否|吗|哪一", c)
                         for c in clauses)
        return cls(topics_in(question), len(clauses)>1 and unresolved)

    def rerank(self, ranking, limit=3):
        """只重排已有召回。每次优先覆盖尚未回答的主题，平分时保留 RRF 顺序。"""
        remaining, chosen = list(ranking), []
        missing = self.required
        while remaining and len(chosen) < limit:
            key = max(remaining, key=lambda k: len(missing & self.topics[k]))
            chosen.append(key)
            remaining.remove(key)
            missing = missing - self.topics[key]
        return chosen

    def validate(self, ids):
        """返回问题类别，无法识别主题时保留模型选证。不能用重复主题凑足两个引用。"""
        if not self.required:
            return None
        covered = [self.topics[k] & self.required for k in ids]
        if not all(covered):
            if self.open_question and not self.required.difference(*covered):
                return None
            return "off_topic"
        if self.required.difference(*covered):
            return "missing_topic"
        if len(covered) == 2 and (covered[0] <= covered[1] or covered[1] <= covered[0]):
            return "redundant"
        return None

    def trim(self, ids):
        """仅移除模型多选的无关项。不能替它主动增加引用，未识别的并列问句留给模型判定。"""
        if self.required and not self.open_question and len(ids)==2:
            matching = [k for k in ids if self.required & self.topics[k]]
            if len(matching)==1 and self.validate(matching) is None:
                return matching
        return ids
