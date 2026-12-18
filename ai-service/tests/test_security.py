from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.security import Principal, get_current_principal, require_role

USER_ID = "10000000-0000-4000-8000-000000000003"


def _token(private_key: str, **claims: object) -> str:
    now = datetime.now(UTC)
    payload: dict[str, object] = {
        "sub": USER_ID,
        "role": "USER",
        "type": "access",
        "iss": "online-auction",
        "aud": "online-auction-api",
        "iat": now,
        "exp": now + timedelta(minutes=5),
    }
    payload.update(claims)
    return jwt.encode(payload, private_key, algorithm="RS256")


def _test_client(settings: Settings) -> TestClient:
    application = create_app(lambda: settings)
    application.state.settings = settings

    @application.get("/test/principal")
    def principal(
        value: Annotated[Principal, Depends(get_current_principal)],
    ) -> dict[str, str]:
        return {"sub": str(value.sub), "role": value.role}

    @application.get("/test/admin", dependencies=[Depends(require_role("ADMIN"))])
    def admin() -> dict[str, bool]:
        return {"ok": True}

    return TestClient(application)


def test_accepts_valid_access_token_and_uses_sub_from_token(
    settings: Settings,
    key_pair: tuple[str, str, object],
) -> None:
    client = _test_client(settings)
    response = client.get(
        "/test/principal",
        headers={
            "Authorization": f"Bearer {_token(key_pair[0])}",
            "x-user-id": "20000000-0000-4000-8000-000000000009",
        },
    )

    assert response.status_code == 200
    assert response.json() == {"sub": str(UUID(USER_ID)), "role": "USER"}


@pytest.mark.parametrize(
    "claims",
    [
        {"sub": None},
        {"role": None},
        {"type": None},
        {"exp": None},
        {"iss": None},
        {"aud": None},
        {"iss": "wrong-issuer"},
        {"aud": "wrong-audience"},
        {"sub": "not-a-uuid"},
        {"role": "OWNER"},
        {"type": "refresh"},
    ],
)
def test_rejects_missing_or_invalid_required_claims(
    settings: Settings,
    key_pair: tuple[str, str, object],
    claims: dict[str, object],
) -> None:
    response = _test_client(settings).get(
        "/test/principal",
        headers={"Authorization": f"Bearer {_token(key_pair[0], **claims)}"},
    )

    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHORIZED"


def test_rejects_expired_token(settings: Settings, key_pair: tuple[str, str, object]) -> None:
    expired = datetime.now(UTC) - timedelta(minutes=1)
    response = _test_client(settings).get(
        "/test/principal",
        headers={"Authorization": f"Bearer {_token(key_pair[0], exp=expired)}"},
    )

    assert response.status_code == 401


def test_rejects_bad_signature(settings: Settings, key_pair: tuple[str, str, object]) -> None:
    other_private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other_private_pem = other_private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    bad_token = _token(other_private_pem)
    response = _test_client(settings).get(
        "/test/principal",
        headers={"Authorization": f"Bearer {bad_token}"},
    )

    assert response.status_code == 401


def test_missing_token_and_spoofed_user_header_do_not_authenticate(
    settings: Settings,
) -> None:
    response = _test_client(settings).get(
        "/test/principal",
        headers={"x-user-id": USER_ID},
    )

    assert response.status_code == 401


def test_rejects_wrong_role_with_403(settings: Settings, key_pair) -> None:
    response = _test_client(settings).get(
        "/test/admin",
        headers={"Authorization": f"Bearer {_token(key_pair[0])}"},
    )

    assert response.status_code == 403
    assert response.json()["code"] == "FORBIDDEN"
