from collections.abc import Callable
from typing import Annotated, Literal
from uuid import UUID

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ValidationError

from app.config import Settings

Role = Literal["USER", "SELLER", "ADMIN"]
_bearer = HTTPBearer(auto_error=False)


class Principal(BaseModel):
    sub: UUID
    role: Role
    type: Literal["access"]
    exp: int


def get_current_principal(
    request: Request,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Depends(_bearer),
    ],
) -> Principal:
    if credentials is None:
        raise HTTPException(status_code=401)

    settings: Settings = request.app.state.settings
    try:
        claims = jwt.decode(
            credentials.credentials,
            settings.jwt_public_key_path.read_text(encoding="utf-8"),
            algorithms=["RS256"],
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
            options={"require": ["sub", "role", "type", "exp", "iss", "aud"]},
        )
        return Principal.model_validate(claims)
    except (jwt.PyJWTError, OSError, ValidationError):
        raise HTTPException(status_code=401) from None


def require_role(*roles: Role) -> Callable[..., Principal]:
    def role_dependency(
        principal: Annotated[Principal, Depends(get_current_principal)],
    ) -> Principal:
        if principal.role not in roles:
            raise HTTPException(status_code=403)
        return principal

    return role_dependency
