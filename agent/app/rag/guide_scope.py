"""将用户明确说过的软件、发布版本和开发平台绑定在一起。模型改写不决定范围。"""
import re
import unicodedata
from app.rag.guide_index import SOURCES

ENGINE = "unreal engine"
ENGINE_NAMES = {ENGINE: r"(?<![a-z])(?:unreal\s*engine|ue|虚幻引擎|虚幻)(?![a-z])",
                "unity": r"(?<![a-z])unity(?![a-z])"}
PLATFORM_NAMES = {
    "windows": r"(?<![a-z])win(?:dows)?(?![a-z])|微软系统|visual studio|windows on arm",
    "mac": r"(?<![a-z])mac(?:book|os| mini)?(?![a-z])|苹果|apple silicon|xcode|\bm[1-9](?![0-9])|(?<![a-z])m[1-9](?![a-z0-9])|sonoma|ventura|rosetta",
    "linux": r"ubuntu|linux|wayland",
}


def normalized(text):
    return unicodedata.normalize("NFKC", text).casefold().strip()


def mentioned(text):
    value = normalized(text)
    names = (key.casefold() for key in SOURCES)
    return {name for name in names if re.search(ENGINE_NAMES.get(name, re.escape(name)), value)}


def canonical_product(name):
    value = normalized(name)
    return next((k for k, pattern in ENGINE_NAMES.items() if re.fullmatch(pattern, value)), value)


def canonical_release(product, value):
    value = normalized(value or "")
    # Unity 6 的内部版本号为 6000.x。保留补丁位，不能拿其他版本的证据代替。
    return re.sub(r"^6000[.]", "6.", value) if product == "unity" else value


def versions(text):
    value = normalized(text)
    found = set()
    for product, pattern in ENGINE_NAMES.items():
        # 只接受紧随产品名的版本。不能把 Xcode、Windows、显卡或 macOS 的版本用作引擎版本。
        for m in re.finditer(pattern + r"\s*(?:编辑器|editor)?\s*(?:版本|v)?\s*(\d+(?:\.\d+)*)(?![\d.])", value):
            found.add(canonical_release(product, m[1]))
            other = re.match(r"\s*(?:或|和|与|、|还是|改成|换成|改用|换到|升级到|升到|到|/)\s*(\d+\.\d+(?:\.\d+)?)", value[m.end():])
            if other:
                found.add(canonical_release(product, other[1]))
    if mentioned(value) & ENGINE_NAMES.keys():
        return found
    return release_mentions(re.sub(r"inventor(?=20)", "inventor ", value), standalone=False)


def release_mentions(value, *, standalone, engine=False):
    """带产品名时识别发行年份。跨轮补充时只接受独立回答、明确版本标签或更正语句。"""
    number = r"\d+\.\d+(?:\.\d+)?" if engine else r"r?20\d{2}(?:[ab]|\.\d+)?"
    found = set()
    for match in re.finditer(r"(?<![\d.])" + number + r"(?![a-z0-9]|\.\d)", value):
        left, right = value[:match.start()].rstrip(), value[match.end():].lstrip()
        if re.search(r"(?:预算|金额|报价|订单|日期|vs|visual studio|xcode|windows|macos|￥|¥)\s*(?:是|为|约|:)?$", left):
            continue
        if re.match(r"(?:年(?!版)|[-/]\d{1,2}\b|个|元|块|件|零件|人民币|万|小时|公斤|毫秒)", right):
            continue
        if standalone:
            labeled = right.startswith("版") or re.search(r"版本(?:其实)?(?:是|为|:)?$", left)
            correction = re.search(r"(?:^|[,。!]|改成|换成|改用|换到|升级到|升到|用的是|我用|那如果|那)(?:是|用)?$", left)
            if not labeled and not (correction and re.match(r"(?:$|呢|后|的话|[,。?！!])", right)):
                continue
        found.add(match[0])
    return found


def advance_scope(previous, text):
    """只接受用户给出的字段。单独补充版本可跨轮保留，切换产品后从空范围重新开始。"""
    names = mentioned(text)
    if len(names) > 1:
        return {}
    product = next(iter(names), previous.get("product"))
    if not product:
        return {}
    if previous.get("product") != product:
        previous = {}
    value = normalized(text)
    releases = versions(text) if names else set()
    platforms = set()
    if product in ENGINE_NAMES:
        platforms = {k for k, pattern in PLATFORM_NAMES.items() if re.search(pattern, value)}
    if not names:
        releases = {canonical_release(product, v) for v in
                    release_mentions(value, standalone=True, engine=product in ENGINE_NAMES)}
    if re.search(r"(?:不确定|不知道|忘了|不清楚).{0,4}版本|版本.{0,4}(?:不确定|不知道|忘了|不清楚)", value):
        releases = set()
        previous = {**previous, "releases":[]}
    return dict(product=product, releases=sorted(releases or previous.get("releases", [])),
                platforms=sorted(platforms or previous.get("platforms", [])))


def resolve_scope(question, history, product):
    """离线回放与线上使用同一组范围绑定规则。历史助手回复不构成用户确认。"""
    scope = {}
    for row in history:
        if row["role"] == "user":
            scope = advance_scope(scope, row["content"])
    scope = advance_scope(scope, question)
    return (mentioned(question) or ({scope["product"]} if scope else set()),
            set(scope.get("releases", [])), set(scope.get("platforms", [])))
