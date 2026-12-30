import pytest
from conftest import sign
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import routes
from app.api.routes import router
from app.core.ocr import Line, Photo


@pytest.fixture
def client(sessions):
    app = FastAPI()
    app.state.sessions = sessions
    app.include_router(router)
    return TestClient(app)


def auth(telegram_id, **kw):
    return {"Authorization": "tma " + sign(telegram_id, **kw)}


def test_bad_signatures(client):
    assert client.get("/api/month").status_code == 401
    assert client.get("/api/month", headers=auth(1, token="9:FAKE")).status_code == 401
    assert client.get("/api/month", headers=auth(1, age=90000)).status_code == 401


def test_consent_required(client):
    body = {"merchant": "такси", "amount_tiyin": 100}
    assert client.post("/api/transactions", json=body, headers=auth(1)).status_code == 403
    assert client.post("/api/consent", headers=auth(1)).status_code == 204
    assert client.post("/api/transactions", json=body, headers=auth(1)).status_code == 201


def test_users_are_isolated(client):
    a, b = auth(1), auth(2)
    for h in (a, b):
        client.post("/api/consent", headers=h)
    body = {"merchant": "такси", "amount_tiyin": 2500000}
    tx = client.post("/api/transactions", json=body, headers=a).json()
    client.put("/api/limits", json={"category": "total", "amount_tiyin": 100}, headers=a)
    url = f"/api/transactions/{tx['id']}"
    assert client.patch(url, json={"verdict": "waste"}, headers=b).status_code == 404
    assert client.delete(url, headers=b).status_code == 404
    other = client.get("/api/month", headers=b).json()
    assert (other["transactions"], other["limits"]) == ([], [])
    client.delete("/api/me", headers=b)
    mine = client.get("/api/month", headers=a).json()
    assert mine["total_tiyin"] == 2500000 and len(mine["limits"]) == 1
    assert client.patch(url, json={"verdict": "waste"}, headers=a).json()["verdict"] == "waste"
    assert client.get("/api/month", headers=a).json()["waste_tiyin"] == 2500000


QR = "https://ofd.soliq.uz/check?t=UZ210317211259&r=77&c=20261130233000&s=123456789012"


def test_receipt_scan(client):
    a, b = auth(1), auth(2)
    for h in (a, b):
        client.post("/api/consent", headers=h)
    seen = client.post("/api/receipts/check", json={"qr": QR}, headers=a).json()
    assert (seen["url"], seen["happened_at"], seen["number"]) == (QR, "2026-11-30T18:30:00+00:00", "77")
    body = {"merchant": "Korzinka", "amount_tiyin": 100, "qr": QR}
    tx = client.post("/api/transactions", json=body, headers=a).json()
    assert tx["happened_at"] == "2026-11-30T18:30:00+00:00"
    # повторный скан не создаёт вторую запись, у другого человека чек свой
    assert client.post("/api/receipts/check", json={"qr": QR}, headers=a).status_code == 409
    assert client.post("/api/transactions", json=body, headers=a).status_code == 409
    assert client.post("/api/transactions", json=body, headers=b).status_code == 201
    # после удаления траты чек можно добавить снова
    client.delete(f"/api/transactions/{tx['id']}", headers=a)
    assert client.post("/api/transactions", json=body, headers=a).status_code == 201


@pytest.mark.parametrize("qr", [
    "http://ofd.soliq.uz/check?t=1&r=1&c=1", "https://ofd.soliq.uz.evil.com/check?t=1&r=1&c=1",
    "https://ofd.soliq.uz@evil.com/check?t=1&r=1&c=1", "https://evil.com/?https://ofd.soliq.uz",
    "https://ofd.soliq.uz/check?t=1", "https://ofd.soliq.uz/check?t=<b>&r=1&c=1", "текст", "",
    "https://[",
])
def test_foreign_qr_is_rejected(client, qr):
    client.post("/api/consent", headers=auth(1))
    response = client.post("/api/receipts/check", json={"qr": qr}, headers=auth(1))
    assert response.status_code == 400


def test_receipt_photo(client, monkeypatch):
    h = auth(1)
    assert client.post("/api/receipts/photo", content=b"x").status_code == 401
    client.post("/api/consent", headers=h)
    assert client.post("/api/receipts/photo", content=b"not image", headers=h).status_code == 400
    big = client.post("/api/receipts/photo", content=b"0" * (10 * 1024 * 1024 + 1), headers=h)
    assert big.status_code == 413
    monkeypatch.setattr(routes, "read_photo", lambda data: Photo(
        shop="Makro", total_tiyin=400000, items=[Line("Non oq", 400000, 2)]))
    seen = client.post("/api/receipts/photo", content=b"x", headers=h).json()
    assert seen["items"] == [{"name": "Non oq", "total_tiyin": 400000, "quantity": 2,
                              "discount_tiyin": 0, "doubt": ""}]
    body = {"merchant": "Лавка", "amount_tiyin": 400000, "items": seen["items"]}
    client.post("/api/transactions", json=body, headers=h)
    tx = client.get("/api/month", headers=h).json()["transactions"][0]
    item = tx["items"][0]
    assert item["unit_tiyin"] == 200000 and item["quantity"] == 2 and item["uzum"] is None
    assert item["search_url"] == "https://uzum.uz/ru/search?query=Non%20oq"
    client.post("/api/consent", headers=auth(2))
    assert client.get("/api/month", headers=auth(2)).json()["transactions"] == []
