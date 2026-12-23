from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def token(private_key: str, user_id: str, role: str = "USER", token_type: str = "access") -> str:
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "sub": user_id,
            "role": role,
            "type": token_type,
            "iss": "online-auction",
            "aud": "online-auction-api",
            "iat": now,
            "exp": now + timedelta(minutes=5),
        },
        private_key,
        algorithm="RS256",
    )


def test_recommendation_routes_require_user_access_token_and_valid_parameters(
    settings: Settings, key_pair: tuple[str, str, object]
) -> None:
    user = str(uuid4())
    headers = {"Authorization": f"Bearer {token(key_pair[0], user)}"}
    paths = ["/api/recommendations/for-me", f"/api/auctions/{uuid4()}/similar"]
    with TestClient(create_app(lambda: settings)) as client:
        for path in paths:
            assert client.get(path, headers={"x-user-id": user}).status_code == 401
            for role in ("ADMIN", "SELLER"):
                assert (
                    client.get(
                        path, headers={"Authorization": f"Bearer {token(key_pair[0], user, role)}"}
                    ).status_code
                    == 403
                )
            assert (
                client.get(
                    path,
                    headers={
                        "Authorization": f"Bearer {token(key_pair[0], user, token_type='refresh')}"
                    },
                ).status_code
                == 401
            )
            for limit in ("0", "51", "abc", "1.5"):
                response = client.get(path, params={"limit": limit}, headers=headers)
                assert response.status_code == 400
                assert {"code", "message", "requestId"} == set(response.json())
        invalid_id = client.get("/api/auctions/not-a-uuid/similar", headers=headers)
        assert invalid_id.status_code == 400
        assert {"code", "message", "requestId"} == set(invalid_id.json())
