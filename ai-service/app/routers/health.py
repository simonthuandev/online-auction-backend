from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.db import check_readiness
from app.errors import error_content

router = APIRouter()


@router.get("/healthz")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
def readiness(request: Request) -> Any:
    settings = request.app.state.settings
    request_id = request.state.request_id
    if check_readiness(settings, request_id):
        return {"status": "ready"}
    return JSONResponse(
        status_code=503,
        content=error_content(request, "SERVICE_NOT_READY", "Service is not ready"),
    )
