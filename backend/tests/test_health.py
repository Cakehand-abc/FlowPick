import pytest
from fastapi.testclient import TestClient

from app.api.v1 import health as health_api
from app.main import app


def test_health_check_returns_ok() -> None:
    with TestClient(app) as client:
        response = client.get("/api/v1/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["app"] == "FlowPick API"


def test_readiness_check_connected(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _fake_check() -> bool:
        return True

    monkeypatch.setattr(health_api, "check_db_connection", _fake_check)
    with TestClient(app) as client:
        response = client.get("/api/v1/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "db": "connected"}


def test_readiness_check_degraded(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _fake_check() -> bool:
        return False

    monkeypatch.setattr(health_api, "check_db_connection", _fake_check)
    with TestClient(app) as client:
        response = client.get("/api/v1/health/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "db": "disconnected"}
