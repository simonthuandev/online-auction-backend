import logging
from collections.abc import Mapping
from uuid import uuid4

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

logger = logging.getLogger("ai_service")


def request_id_for(request: Request) -> str:
    request_id = getattr(request.state, "request_id", None)
    return request_id or str(uuid4())


def error_response(
    request: Request,
    status_code: int,
    code: str,
    message: str,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    request_id = request_id_for(request)
    return JSONResponse(
        status_code=status_code,
        headers={**(headers or {}), "X-Request-Id": request_id},
        content={
            "code": code,
            "message": message,
            "requestId": request_id,
        },
    )


async def handle_http_exception(request: Request, error: Exception) -> JSONResponse:
    if not isinstance(error, HTTPException):
        return error_response(request, 500, "INTERNAL_SERVER_ERROR", "Internal server error")
    code, message = {
        400: ("INVALID_REQUEST", "Invalid request"),
        401: ("UNAUTHORIZED", "Unauthorized"),
        403: ("FORBIDDEN", "Forbidden"),
        404: ("NOT_FOUND", "Not found"),
        405: ("METHOD_NOT_ALLOWED", "Method not allowed"),
        409: ("CONFLICT", "Conflict"),
    }.get(error.status_code, ("REQUEST_FAILED", "Request failed"))
    return error_response(request, error.status_code, code, message, error.headers)


async def handle_validation_error(request: Request, _error: Exception) -> JSONResponse:
    status_code = 400 if request.url.path.startswith("/api/admin/fraud/cases") else 422
    return error_response(request, status_code, "INVALID_REQUEST", "Invalid request")


async def handle_unexpected_exception(request: Request, error: Exception) -> JSONResponse:
    logger.error(
        "unhandled_request_error",
        extra={
            "request_id": request_id_for(request),
            "reason_type": type(error).__name__,
        },
    )
    return error_response(
        request,
        500,
        "INTERNAL_SERVER_ERROR",
        "Internal server error",
    )


def error_content(
    request: Request,
    code: str,
    message: str,
) -> dict[str, str]:
    request_id = request_id_for(request)
    return {
        "code": code,
        "message": message,
        "requestId": request_id,
    }
