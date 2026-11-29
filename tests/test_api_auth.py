import base64
import importlib

import pytest

pytest.importorskip("httpx")


def _client(monkeypatch, password):
    monkeypatch.setenv("APP_PASSWORD", password)
    monkeypatch.delenv("ENABLE_SCHEDULER", raising=False)
    import src.api as api
    api = importlib.reload(api)
    from fastapi.testclient import TestClient
    return TestClient(api.app)


def test_password_required_when_set(monkeypatch):
    c = _client(monkeypatch, "s3cret")
    assert c.get("/healthz").status_code == 200            # health check stays open
    r = c.get("/api/glossary")
    assert r.status_code == 401 and "Basic" in r.headers["www-authenticate"]
    bad = base64.b64encode(b"me:wrong").decode()
    assert c.get("/api/glossary", headers={"Authorization": f"Basic {bad}"}).status_code == 401
    good = base64.b64encode(b"anyone:s3cret").decode()
    assert c.get("/api/glossary", headers={"Authorization": f"Basic {good}"}).status_code == 200


def test_open_when_no_password(monkeypatch):
    c = _client(monkeypatch, "")
    assert c.get("/api/glossary").status_code == 200
