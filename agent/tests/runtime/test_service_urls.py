"""跨服务寻址回归。隔离 Python 进程以覆盖服务首次导入时读取配置的行为。"""
import os
from pathlib import Path
import subprocess
import sys

import pytest

from app.infrastructure.service_urls import store_origin


def test_default_store_and_service_dns(monkeypatch):
    monkeypatch.delenv("SALEGENT_STORE_URL", raising=False)
    assert store_origin() == "http://127.0.0.1:18080"
    monkeypatch.setenv("SALEGENT_STORE_URL", "http://commerce:18080/")
    assert store_origin() == "http://commerce:18080"


@pytest.mark.parametrize("value", ["", "commerce:18080", "https://store/api", "http://store?next=x",
                                   "https://name:secret@store", "http://store:66000", "file:///tmp/x"])
def test_invalid_origin_never_falls_back_or_logs_credentials(monkeypatch, value):
    monkeypatch.setenv("SALEGENT_STORE_URL", value)
    with pytest.raises(ValueError, match="SALEGENT_STORE_URL") as exc:
        store_origin()
    assert "secret" not in str(exc.value)


def test_service_address_is_shared_by_customer_order_and_staff_clients():
    code = """
import asyncio
from datetime import date
import httpx
from app.api import chat as chat_api
from app.knowledge.main import app

# 拦截所有出站 HTTP 调用，防止测试触达真实商城。
calls = []
async def upstream(request):
    assert str(request.url).startswith("http://commerce:19000/api/")
    path = request.url.path
    calls.append(path)
    if path == "/api/admin/employees/knowledge-access":
        assert request.headers["cookie"] == "SALEGENT_STAFF=staff"
        assert request.headers["x-staff-session"] == "a" * 64
        return httpx.Response(403)
    assert request.headers["cookie"] == "SALEGENT_ACCESS=buyer"
    assert "x-staff-session" not in request.headers
    return httpx.Response(200, json={"code":1, "data":[] if path.endswith("orders") else {"id":7}})

async def exercise():
    client = httpx.AsyncClient
    httpx.AsyncClient = lambda **kw: client(**{**kw, "transport":httpx.MockTransport(upstream)})
    assert (await chat_api.verify_login("buyer"))["id"] == 7
    assert await chat_api.OrderTools("buyer").list_my_orders(date.today()) == {"orders":[]}
    async with client(transport=httpx.ASGITransport(app=app), base_url="http://agent") as browser:
        result = await browser.get("/api/admin/knowledge", headers={
            "cookie":"SALEGENT_STAFF=staff; SALEGENT_ACCESS=buyer", "x-staff-session":"a"*64})
        assert result.status_code == 403
    assert calls == ["/api/user/account/me", "/api/user/orders", "/api/admin/employees/knowledge-access"]

asyncio.run(exercise())
"""
    subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[2],
                   env=dict(os.environ, SALEGENT_STORE_URL="http://commerce:19000/", SALEGENT_REDIS_ENABLED="false"),
                   check=True, timeout=20)
