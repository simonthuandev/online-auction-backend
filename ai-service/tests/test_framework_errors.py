import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


@pytest.mark.parametrize(
    ("method", "url", "status", "code", "message"),
    [
        ("GET", "/missing-route", 404, "NOT_FOUND", "Not found"),
        ("POST", "/healthz", 405, "METHOD_NOT_ALLOWED", "Method not allowed"),
        ("GET", "/test/number?value=abc", 422, "INVALID_REQUEST", "Invalid request"),
    ],
)
def test_framework_errors_use_platform_envelope(
    settings: Settings, method, url, status, code, message
):
    app = create_app(lambda: settings)

    @app.get("/test/number")
    def number(value: int) -> int:
        return value

    request_id = "71cfb114-6a5a-45eb-8e95-2f63b7740c43"
    with TestClient(app) as client:
        response = client.request(method, url, headers={"X-Request-Id": request_id})

    assert response.status_code == status
    assert response.headers["X-Request-Id"] == request_id
    assert response.json() == {"code": code, "message": message, "requestId": request_id}
    if status == 405:
        assert "GET" in response.headers["allow"].split(", ")
