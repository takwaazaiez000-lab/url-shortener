import fakeredis
import pytest

import app as app_module


@pytest.fixture
def redis_db(monkeypatch):
    """A fresh in-memory fake Redis for every test (no real Redis needed)."""
    fake = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(app_module, "r", fake)
    return fake


@pytest.fixture
def client(redis_db):
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()