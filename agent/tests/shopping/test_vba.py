import httpx
import pytest

from app.main import app


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
        yield api


@pytest.mark.anyio
@pytest.mark.parametrize("os,lt,expected", [
    ("Windows", False, "INTERFACE_SUPPORTED"),
    ("Windows", True, "BLOCKED"),
    ("macOS", True, "BLOCKED"),
    ("macOS", False, "BLOCKED"),
])
async def test_interface(client, os, lt, expected):
    response = await client.post("/vba", json={"platform": os, "lt": lt})
    assert response.json()["status"] == expected
    assert response.json()["source"].startswith("https://help.autodesk.com/")


@pytest.mark.anyio
async def test_bad_input(client):
    response = await client.post("/vba", json={"platform": "other", "lt": False})
    assert response.status_code == 422
