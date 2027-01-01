"""重放同一条选购链。真实 ASGI、运行时和临时 SQLite，模型和商城使用本地替身。"""
import json
from unittest.mock import AsyncMock

import httpx
import pytest

from app.api import chat as chat_api
from app.shopping.attributes import file_schemas
from tests.api.test_chat import URL, call, chat


@pytest.mark.anyio
@pytest.mark.parametrize("new_ram, status", [(16, 412), (48, 200)])
async def test_original_position_after_reload_and_same_price_reconfiguration(
    chat, monkeypatch, tmp_path, new_ram, status
):
    client, model = chat
    user = dict(id=72, username="replay")
    binding = "account:" + chat_api.owner_key(user)
    client.cookies.set("SALEGENT_ACCESS", "test-buyer")
    monkeypatch.setattr(chat_api, "verify_login", AsyncMock(return_value=user))
    monkeypatch.setenv("SALEGENT_BOUNDED_CATALOG", "true")
    monkeypatch.setattr(chat_api, "STORE_URL", "http://store.invalid")
    minimum = dict(field="ram_gb", operator="gte", value=32)
    # 商城先返回 B，模型也首选 B，页面却先展示 A。改配时 B 仍有货且符合条件。
    groups = [
        dict(model=dict(id=sku, name=sku, category="laptop", contentVersion=1),
             variants=[dict(skuId=sku, totalFen=600000, available=stock, attributes=dict(ram_gb=ram))])
        for sku, ram, stock in [("B", "64", 7), ("A", "32", 2)]
    ]
    requests, searches = [], []
    original_send = httpx.AsyncClient.send

    async def intercept(http, request, **kwargs):
        if http is client:
            return await original_send(http, request, **kwargs)  # test_chat 的 ASGITransport
        method, path = request.method, request.url.path
        requests.append((method, path))
        assert request.url.host == "store.invalid"
        if (method, path) == ("GET", "/api/user/product/schema"):
            data = [file_schemas()["laptop"]]
        else:
            if (method, path) == ("POST", "/api/user/product/search"):
                query = json.loads(request.content)
                assert query["category"] == "laptop" and query["filters"] == [minimum]
                ids = query.get("ids", [])
                searches.append(ids)
            else:
                assert (method, path) == ("GET", "/api/user/product/candidates")
                ids = request.url.params.get_list("ids")
            found = []
            for group in groups:
                item = group["variants"][0]
                if ids and item["skuId"] not in ids:
                    continue
                # 原卡复查可读到 16GB，携带旧约束的检索必须排除它。
                if method == "POST" and int(item["attributes"]["ram_gb"]) < 32:
                    continue
                found.append(group)
            data = dict(groups=found, categories=[])
        return httpx.Response(200, request=request, json=dict(code=1, data=data))

    monkeypatch.setattr(httpx.AsyncClient, "send", intercept)
    model.side_effect = [
        call("catalog", category="laptop", filters=[minimum], display_limit=2),
        call("show_products", skus=["A", "B"], focus=["ram_gb"],
             comparison=dict(sku="B", field="ram_gb", direction="max")),
        call("catalog", inspect_only=True, display_limit=1),
        call("show_products", skus=["B"], focus=["stock"]),
        call("prepare_purchase", position=1),
    ]

    async def turn(question, prior=None, **extra):
        body = dict(question=question, **extra)
        if prior:
            body.update(continuation=prior["continuation"], expected_revision=prior["revision"])
        result = await client.post(URL, json=body)
        assert result.status_code == 200, result.text
        return result.json()

    offer = await turn("内存至少 32GB，给我推荐两款笔记本，按 A、B 展示，优先内存大的。")
    assert [p["sku"] for p in offer["products"]] == ["A", "B"]
    inspect = await turn("只查第二款的库存。", offer)
    assert [(p["sku"], p["stock"]) for p in inspect["products"]] == [("B", 7)]
    assert any(f["ref"] == "product_1.stock" and f["sku"] == "B" for f in inspect["fact_refs"])

    def reload():
        # 替换存储对象，强制经真实序列化快照恢复，保留同一登录身份和续接码。
        db = chat_api.ChatSessions(tmp_path / "chat.db")
        monkeypatch.setattr(chat_api, "sessions", db)
        return db.load(offer["continuation"], [binding])

    revision, saved = reload()
    assert revision == inspect["revision"] == 2
    assert saved.recent == ["A", "B"] and [c["sku"] for c in saved.inspected] == ["B"]
    assert [c["sku"] for c in saved.cards if c.get("recommended_at_display")] == ["B"]
    assert saved.requirements["filters"] == [minimum]
    preview = await turn("买原来展示的第一款。", inspect, page=dict(kind="product", sku="B"))
    assert preview["action"] == "purchase" and preview["preview_active"]
    assert preview["preview_fields"] == ["ram_gb"]
    assert [(p["sku"], p["specs"]["ram_gb"], p["yuan"], p["content_version"])
            for p in preview["products"]] == [("A", "32", 6000, 1)]
    revision, saved = reload()
    assert revision == preview["revision"] == 3
    assert saved.previews == ["A"] and saved.preview_snapshot["sku"] == "A"
    assert saved.preview_snapshot["configuration"] == {"ram_gb": "32"}
    assert searches == [[], ["A"]]

    groups[1]["model"]["contentVersion"] = 2
    groups[1]["variants"][0]["attributes"]["ram_gb"] = str(new_ram)
    searches.clear()
    response = await client.post(URL, json=dict(question="重新核对", continuation=preview["continuation"],
                                 expected_revision=revision, refresh_preview="A", client_request_id="recheck"))
    assert response.status_code == status, response.text
    assert searches == [["A"]] and model.await_count == 5
    assert set(requests) == {("GET", "/api/user/product/schema"), ("GET", "/api/user/product/candidates"),
                             ("POST", "/api/user/product/search")}
    result = response.json()
    current, stored = reload()
    assert stored.requirements["filters"] == [minimum]
    assert stored.preview_snapshot["shown_fen"] == 600000
    if status == 412:
        assert not result.get("products") and not result.get("action") and not result.get("preview_active")
        assert current == revision and stored.preview_snapshot == saved.preview_snapshot
    else:
        assert result["action"] == "purchase" and result["preview_active"] and result["model_calls"] == 0
        assert [(p["sku"], p["specs"]["ram_gb"], p["yuan"], p["content_version"])
                for p in result["products"]] == [("A", "48", 6000, 2)]
        assert current == revision + 1 and stored.previews == ["A"]
        assert stored.preview_snapshot["content_version"] == 2
        assert stored.preview_snapshot["configuration"] == {"ram_gb": "48"}
