"""Authenticated view/watch collection."""

from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.exc import IntegrityError

from app.messaging.errors import PermanentMessageError
from app.projections.repository import parse_datetime
from app.recommend.interactions import accept_api_event
from app.security import Principal, require_role

router = APIRouter()


@router.post("/api/events", status_code=202)
async def post_event(
    request: Request,
    principal: Annotated[Principal, Depends(require_role("USER"))],
) -> dict[str, str]:
    key = request.headers.get("Idempotency-Key")
    if key is None or not 1 <= len(key) <= 128:
        raise HTTPException(status_code=400)
    try:
        body = await request.json()
        if not isinstance(body, dict) or set(body) != {"auctionId", "type", "occurredAt"}:
            raise ValueError("invalid body")
        if not isinstance(body["auctionId"], str):
            raise ValueError("invalid auction ID")
        auction_id = UUID(body["auctionId"])
        kind = body["type"]
        if kind not in ("view", "watch"):
            raise ValueError("invalid type")
        occurred_at = parse_datetime(body["occurredAt"])
        if occurred_at > datetime.now(UTC) + timedelta(minutes=5):
            raise ValueError("future event")
    except (ValueError, TypeError, KeyError, PermanentMessageError) as error:
        raise HTTPException(status_code=400) from error

    consumer = request.app.state.consumer
    try:
        async with consumer._session_factory() as session:
            async with session.begin():
                event_id, conflict = await accept_api_event(
                    session, principal.sub, auction_id, kind, occurred_at, key
                )
                if conflict:
                    raise HTTPException(status_code=409)
    except IntegrityError as error:
        raise HTTPException(status_code=409) from error
    return {"eventId": str(event_id), "status": "accepted"}
