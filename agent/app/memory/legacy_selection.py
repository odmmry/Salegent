"""仅读取旧版 SQLite 会话和已保存方案。工具协议与新写入的快照不再接受这些独立字段。"""

from app.shopping.values import storage_gb

LEGACY = {
    "min_ram_gb": ("ram_gb","gte"),
    "min_ssd_gb": ("ssd_label","gte"),
    "max_weight_g": ("weight_g","lte"),
    "os_family": ("os","starts_with"),
    "exclude_os": ("os","not_starts_with"),
}


def upgrade(data):
    result = dict(data)
    filters = []
    for cond in result.get("filters", []):
        if cond["field"]=="ssd_label" and cond["operator"]=="eq" and isinstance(cond["value"],str):
            size = storage_gb(cond["value"])
            if size is not None:
                cond = dict(cond,value=size)
        filters.append(cond)
    for old, (key, op) in LEGACY.items():
        value = result.pop(old, None)
        if value is not None:
            cond = dict(field=key, operator=op, value=value)
            if cond not in filters:
                filters.append(cond)
    if filters:
        result["filters"] = filters
    if priority := result.get("priority"):
        keys = [priority] if isinstance(priority,str) else priority
        keys = list(dict.fromkeys(LEGACY[k][0] if k in LEGACY else k for k in keys))
        result["priority"] = keys[0] if len(keys)==1 else keys
    return result
