from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def test_healthz_does_not_depend_on_database(settings: Settings, monkeypatch) -> None:
    def database_must_not_be_checked(*_args) -> bool:
        raise AssertionError("liveness must not call database readiness")

    monkeypatch.setattr("app.routers.health.check_readiness", database_must_not_be_checked)
    with TestClient(create_app(lambda: settings)) as client:
        response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readyz_returns_ready_when_database_and_migrations_are_ready(
    settings: Settings,
    monkeypatch,
) -> None:
    monkeypatch.setattr("app.routers.health.check_readiness", lambda *_args: True)
    with TestClient(create_app(lambda: settings)) as client:
        response = client.get("/readyz")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "dependencies": {
            "database": "ready",
            "broker": "ready",
            "relay": "disabled",
            "bootstrap": "disabled",
        },
    }


def test_readyz_reports_broker_degraded_without_failing_database(
    settings: Settings,
    monkeypatch,
) -> None:
    monkeypatch.setattr("app.routers.health.check_readiness", lambda *_args: True)
    with TestClient(create_app(lambda: settings)) as client:
        client.app.state.consumer._status = "degraded"
        response = client.get("/readyz")

    assert response.status_code == 200
    assert response.json()["status"] == "degraded"
    assert response.json()["dependencies"] == {
        "database": "ready",
        "broker": "degraded",
        "relay": "disabled",
        "bootstrap": "disabled",
    }


def test_readyz_reports_relay_degraded_without_failing_database(
    settings: Settings,
    monkeypatch,
) -> None:
    monkeypatch.setattr("app.routers.health.check_readiness", lambda *_args: True)
    with TestClient(create_app(lambda: settings)) as client:
        client.app.state.relay._status = "degraded"
        response = client.get("/readyz")

    assert response.status_code == 200
    assert response.json()["status"] == "degraded"
    assert response.json()["dependencies"]["relay"] == "degraded"
    assert response.json()["dependencies"]["broker"] == "degraded"


def test_readyz_returns_platform_error_envelope_when_not_ready(
    settings: Settings,
    monkeypatch,
) -> None:
    monkeypatch.setattr("app.routers.health.check_readiness", lambda *_args: False)
    with TestClient(create_app(lambda: settings)) as client:
        response = client.get("/readyz")

    assert response.status_code == 503
    assert response.json()["code"] == "SERVICE_NOT_READY"
    assert response.json()["message"] == "Service is not ready"
    assert response.json()["requestId"] == response.headers["x-request-id"]


def test_readyz_uses_valid_incoming_request_id(
    settings: Settings,
    monkeypatch,
) -> None:
    monkeypatch.setattr("app.routers.health.check_readiness", lambda *_args: False)
    request_id = "71cfb114-6a5a-45eb-8e95-2f63b7740c43"
    with TestClient(create_app(lambda: settings)) as client:
        response = client.get("/readyz", headers={"x-request-id": request_id})

    assert response.headers["x-request-id"] == request_id
    assert response.json()["requestId"] == request_id
