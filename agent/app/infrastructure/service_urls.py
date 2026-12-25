"""服务间目标由部署环境指定，不能由用户消息或工具参数覆盖。"""
import os
import re

import httpx


def service_origin(name, default):
    raw = os.getenv(name, default)
    try:
        url = httpx.URL(raw)
        if (re.fullmatch(r"https?://[^\s\\/?#@]+/?", raw) and url.host
                and (url.port is None or 1 <= url.port <= 65535)):
            return str(url).rstrip("/")
    except (httpx.InvalidURL, ValueError):
        pass
    # 不能把含凭据的错误地址写入启动日志，也不静默切回另一套商城。
    raise ValueError(f"{name} 需为 HTTP(S) 服务地址，仅含协议、主机和可选端口")


def store_origin():
    return service_origin("SALEGENT_STORE_URL", "http://127.0.0.1:18080")


STORE_URL = store_origin()
KNOWLEDGE_URL = service_origin("SALEGENT_KNOWLEDGE_URL", "http://127.0.0.1:18083")
