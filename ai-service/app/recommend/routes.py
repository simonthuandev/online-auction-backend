"""R16 public recommendation API and exposure logging."""

from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field

from app.errors import request_id_for
from app.messaging.consumer import RabbitMQConsumer
from app.projections.rest_client import SourceNotFoundError, SourceRestError
from app.recommend.cache import RecommendationResult
from app.recommend.fallback import RecommendationService
from app.recommend.logging import record_recommendation
from app.security import Principal, require_role


class RecommendationRoute(APIRoute):
    """D01 requires HTTP 400 for invalid recommendation query/path parameters."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError as error:
                raise HTTPException(status_code=400) from error

        return handle


router = APIRouter(route_class=RecommendationRoute)
User = Annotated[Principal, Depends(require_role("USER"))]
Limit = Annotated[int, Query(ge=1, le=50)]


class ItemResponse(BaseModel):
    auctionId: UUID
    score: Annotated[float, Field(ge=0, le=1)]


class ForMeResponse(BaseModel):
    items: list[ItemResponse]
    source: Literal["hybrid", "cold_start", "fallback"]


class SimilarResponse(BaseModel):
    items: list[ItemResponse]
    source: Literal["content", "fallback"]


async def _recommend(
    request: Request,
    user: UUID,
    limit: int,
    source_id: UUID | None,
) -> ForMeResponse | SimilarResponse:
    service: RecommendationService = request.app.state.recommendation_service
    consumer: RabbitMQConsumer = request.app.state.consumer
    now = datetime.now(UTC)
    async with consumer._session_factory() as session, session.begin():
        result: RecommendationResult
        if source_id is None:
            result = await service.for_me(session, user, now=now, limit=limit)
            response: ForMeResponse | SimilarResponse = ForMeResponse.model_validate(
                {
                    "items": [
                        ItemResponse(auctionId=item.auction_id, score=item.score)
                        for item in result.items
                    ],
                    "source": result.source,
                }
            )
        else:
            try:
                result = await service.similar(session, user, source_id, now=now, limit=limit)
            except SourceNotFoundError as error:
                raise HTTPException(status_code=404) from error
            except SourceRestError as error:
                raise HTTPException(status_code=503) from error
            response = SimilarResponse.model_validate(
                {
                    "items": [
                        ItemResponse(auctionId=item.auction_id, score=item.score)
                        for item in result.items
                    ],
                    "source": result.source,
                }
            )
        await record_recommendation(
            session,
            request_id=UUID(request_id_for(request)),
            user_id=user,
            kind="similar" if source_id is not None else "for_me",
            source_auction_id=source_id,
            limit=limit,
            result=result,
            created_at=datetime.now(UTC),
        )
    return response


@router.get(
    "/api/recommendations/for-me",
    response_model=ForMeResponse,
    operation_id="ai_get__api_recommendations_for-me",
)
async def for_me(request: Request, principal: User, limit: Limit = 10) -> ForMeResponse:
    response = await _recommend(request, principal.sub, limit, None)
    assert isinstance(response, ForMeResponse)
    return response


@router.get(
    "/api/auctions/{id}/similar",
    response_model=SimilarResponse,
    operation_id="ai_get__api_auctions_id_similar",
)
async def similar(
    request: Request, principal: User, id: UUID, limit: Limit = 10
) -> SimilarResponse:
    response = await _recommend(request, principal.sub, limit, id)
    assert isinstance(response, SimilarResponse)
    return response
