import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import pytest
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.core import service
from app.db.models import Base
from app.db.session import make_sessions

TOKEN = "123456:TEST"


def sign(telegram_id: int, age: int = 0, token: str = TOKEN) -> str:
    data = {"auth_date": str(int(time.time()) - age),
            "user": json.dumps({"id": telegram_id, "first_name": "T"})}
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)


@pytest.fixture
def sessions(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "bot_token", TOKEN)
    monkeypatch.setattr(settings, "photos_dir", tmp_path / "photos")
    monkeypatch.setattr(settings, "copies_dir", tmp_path / "copies")
    maker = make_sessions("sqlite://", poolclass=StaticPool,
                          connect_args={"check_same_thread": False})
    Base.metadata.create_all(maker.kw["bind"])
    return maker


@pytest.fixture
def s(sessions):
    with sessions() as session:
        yield session


@pytest.fixture
def user(s):
    return service.give_consent(s, 1)
