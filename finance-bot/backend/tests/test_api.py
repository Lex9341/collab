import pytest
from conftest import sign
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import router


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
