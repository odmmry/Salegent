"""按产品、版本、平台和功能核对兼容性，缺少证据时保留未知。"""


def evaluate(requirements, platform, facts):
    """仅检查单个必用功能。需求未知时追问，证据缺失或冲突时保留未知。"""
    if requirements.get("local") is False:
        return "NOT_REQUIRED"
    if requirements.get("local") is not True or not all(
        requirements.get(key) for key in ("product", "year", "feature")
    ):
        return "CLARIFY"
    values = {
        fact["supported"] for fact in facts
        if fact["platform"] == platform
        and all(fact[k] == requirements[k] for k in ("product", "year", "feature"))
    }
    if len(values) != 1:
        return "UNKNOWN"
    return "INTERFACE_SUPPORTED" if True in values else "BLOCKED"
