"""One-time setup-code claim used by marketplace images."""

import hashlib

import pytest

from app.core.config import settings
from app.services import bootstrap


class FakeDB:
    def __init__(self):
        self.rows = {}

    def get(self, model, key):
        return self.rows.get(key)

    def add(self, obj):
        self.rows[obj.key] = obj

    def flush(self):
        pass

    def rollback(self):
        pass


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(settings, "setup_code_sha256", hashlib.sha256(b"i-0123456789abcdef0").hexdigest())
    monkeypatch.setattr(settings, "setup_code_hint", "your EC2 instance ID")
    monkeypatch.setattr(bootstrap, "create_admin_token", lambda db, **kw: "ae_live_test")
    bootstrap._failures.clear()
    yield
    bootstrap._failures.clear()


def test_status_and_single_claim():
    db = FakeDB()
    assert bootstrap.claim_status(db) == {"available": True, "claimed": False, "hint": "your EC2 instance ID"}
    assert bootstrap.claim(db, "  i-0123456789abcdef0\n", email="o@example.com") == "ae_live_test"
    assert bootstrap.claim_status(db)["available"] is False
    with pytest.raises(bootstrap.ClaimError) as e:
        bootstrap.claim(db, "i-0123456789abcdef0")
    assert e.value.status == 409


def test_wrong_code_and_rate_limit():
    db = FakeDB()
    for _ in range(bootstrap.MAX_FAILURES):
        with pytest.raises(bootstrap.ClaimError) as e:
            bootstrap.claim(db, "guess")
        assert e.value.status == 403
    with pytest.raises(bootstrap.ClaimError) as e:
        bootstrap.claim(db, "i-0123456789abcdef0")  # even the right code waits
    assert e.value.status == 429


def test_disabled_without_code(monkeypatch):
    monkeypatch.setattr(settings, "setup_code_sha256", "")
    db = FakeDB()
    assert bootstrap.claim_status(db)["available"] is False
    with pytest.raises(bootstrap.ClaimError) as e:
        bootstrap.claim(db, "anything")
    assert e.value.status == 404
