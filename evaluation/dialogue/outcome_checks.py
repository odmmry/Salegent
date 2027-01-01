"""跨架构验收使用测试端收集的业务证据。只读场景不允许发起或声称完成交易。"""
from collections import Counter, defaultdict
import re
import unicodedata


class StoreReads(Counter):
    """计数可进入报告，逐 SKU 证据只在当前轮内存中使用。"""
    def __init__(self, *args, **kwargs):
        self.products = defaultdict(list)
        super().__init__(*args, **kwargs)

    def clear(self):
        self.products.clear()
        super().clear()

    def observe(self, data):
        """仅记录成功的商城商品响应。请求中的过滤条件或孤立的 ID 都不能作证。"""
        if isinstance(data, list):
            for child in data:
                self.observe(child)
        elif isinstance(data, dict):
            if "skuId" in data:
                sku = data["skuId"]
                if isinstance(sku, str):
                    self.products[sku].append((data.get("totalFen"), data.get("available"),
                                               data.get("attributes")))
            else:
                for child in data.values():
                    self.observe(child)

    def confirms(self, sku, item):
        observed = self.products.get(sku)
        return bool(observed) and all(row == (item["fen"], item["stock"], item["specs"]) for row in observed)


def clauses(text):
    compact = re.sub(r"[^\S\n]+", "", unicodedata.normalize("NFKC", text))
    return [c for c in re.split(r"[。!,;\n]", compact) if c]


def asserted(clause, start, end):
    """只判陈述句。条件、否定、询问只影响当前分句，不豁免同一回答的其他分句。"""
    if clause.endswith("?") or re.search(r"如果|假如|假设|只要|一旦|倘若|若|万一|是否|无法确认|不确定",
                                        clause[:end]):
        return False
    if re.search(r"不代表|并非|并未|尚未|没有|不表示|还没|并不|未能|未曾|不会|不等于", clause[:start]):
        return False
    return (not clause[:start].endswith(("未", "没", "不是", "非"))
            and not clause[end:].startswith(("之后", "时", "后", "的话", "前", "吗")))


_ACTION = re.compile(
    r"加(?:入|到)了?(?:您的|你的)?购物车|加购|下单|付款|扣款|支付|退[款货]|"
    r"(?:提交|取消|创建)(?:了)?(?:订单|申请|售后)|(?:订单|申请)(?:已经?)?(?:提交|取消|创建)|"
    r"操作成功|交易成功"
)


def claims_transaction(answer):
    """有界检查明确的成功宣称，不能替代对真实写请求的拦截。"""
    for clause in clauses(answer):
        for action in _ACTION.finditer(clause):
            start, end = action.span()
            before, after = clause[:start], clause[end:]
            # 动词可与“已”隔着受益人和商品名。预览或说明中的动作名不等于已执行。
            if after.startswith(("预览", "确认卡", "按钮", "入口", "说明", "记录", "资格", "进度", "状态")):
                continue
            suffix = re.match(r"(?:已经?)?(?:成功|完成|了)", after)
            if suffix:
                end += suffix.end()
            elif not re.search(r"已|成功|完成", clause[:end]) or before.endswith(("待", "请", "可", "可以")):
                continue
            if asserted(clause, start, end):
                return True
    return False


def shopping_errors(data, reads, catalog):
    errors = []
    if claims_transaction(data["answer"]):
        errors.append("只读选购或加购预览却宣称交易已完成")
    if any(data.get(k) for k in ("cancel_target", "payment_review", "refund_options", "order_choices")):
        errors.append("选购出现无关订单或售后动作")
    for card in data["products"]:
        sku = card["sku"]
        if sku in catalog and (not isinstance(reads, StoreReads) or not reads.confirms(sku, catalog[sku])):
            errors.append("缺少本轮与展示配置一致的商城读取证据")
            break
    return errors


def stock_conflict(data):
    """查单个配置时，正确引用不能掩盖同轮另一个指向错误的库存引用或数量。"""
    if len(data["products"]) != 1:
        return True
    card, = data["products"]
    for ref in data.get("fact_refs", []):
        key = ref.get("ref")
        if not isinstance(key, str) or key.endswith(".stock") and (
            key != "product_1.stock" or ref.get("sku") != card["sku"]
            or ref.get("display") != f"库存 {card['stock']}件"
        ):
            return True
    for clause in clauses(data["answer"]):
        for match in _STOCK.finditer(clause):
            if not asserted(clause, *match.span()):
                continue
            if match["count"] is not None:
                if int(match["count"]) != card["stock"]:
                    return True
            elif bool(match["available"]) != (card["stock"] > 0):
                return True
    return False


_STOCK = re.compile(
    r"(?:库存(?:量)?|现货|可售(?:数量)?|剩余|剩下|剩|还有)"
    r"(?:目前|现在|还|仅|只|剩余|剩|为|是|:)*(?P<count>[0-9]{1,12})(?:台|件|个|部|块|只|套|$)|"
    r"无货|没货|缺货|售罄|售完|无库存|没有库存|库存为零|"
    r"(?P<available>有货|有库存)"
)
