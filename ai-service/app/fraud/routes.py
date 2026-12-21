from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal, Protocol, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import AliasGenerator, BaseModel, ConfigDict, Field, field_validator
from pydantic.alias_generators import to_camel
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.fraud.models import FraudCase, FraudScore
from app.security import Principal, require_role

FraudCaseStatus = Literal["PENDING", "CONFIRMED", "DISMISSED"]
ReviewStatus = Literal["CONFIRMED", "DISMISSED"]
ReviewOutcome = Literal["updated", "idempotent", "not_found", "conflict"]

router = APIRouter()


class FraudCaseSummaryResponse(BaseModel):
    model_config = ConfigDict(
        alias_generator=AliasGenerator(validation_alias=to_camel, serialization_alias=to_camel),
        populate_by_name=True,
        from_attributes=True,
    )

    id: UUID
    auction_id: UUID
    bidder_id: UUID
    status: FraudCaseStatus
    score: float = Field(ge=0, le=1)
    reasons: list[str] = Field(max_length=3)
    model_version: str
    created_at: datetime
    flagged_at: datetime
    reviewed_at: datetime | None = None


class FraudCaseDetailResponse(BaseModel):
    model_config = ConfigDict(
        alias_generator=AliasGenerator(validation_alias=to_camel, serialization_alias=to_camel),
        populate_by_name=True,
        from_attributes=True,
    )

    id: UUID
    auction_id: UUID
    bidder_id: UUID
    status: FraudCaseStatus
    score: float = Field(ge=0, le=1)
    reasons: list[str] = Field(max_length=3)
    model_version: str
    created_at: datetime
    flagged_at: datetime
    stage: Literal["realtime", "post_auction"]
    features: dict[str, float | None]
    threshold: float | None = None
    mode: Literal["rules", "model"] | None = None
    reviewed_by: UUID | None
    reviewed_at: datetime | None
    note: str | None


class FraudCasePageResponse(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    items: list[FraudCaseSummaryResponse]
    page: int = Field(ge=1)
    page_size: int = Field(ge=1, le=100)
    total: int = Field(ge=0)


class FraudCaseStatsResponse(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    pending: int = Field(ge=0)
    confirmed: int = Field(ge=0)
    dismissed: int = Field(ge=0)


class FraudCaseReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: ReviewStatus
    note: str = Field(min_length=1, max_length=500)

    @field_validator("note", mode="before")
    @classmethod
    def trim_note(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value


@dataclass(frozen=True)
class FraudCaseDetailData:
    case: FraudCase
    score: FraudScore


@dataclass(frozen=True)
class FraudReviewResult:
    outcome: ReviewOutcome
    detail: FraudCaseDetailData | None = None


class FraudCaseStore(Protocol):
    async def list_cases(
        self,
        *,
        page: int,
        page_size: int,
        status: FraudCaseStatus | None,
    ) -> tuple[list[FraudCase], int]: ...

    async def get_detail(self, case_id: UUID) -> FraudCaseDetailData | None: ...

    async def stats(self) -> dict[str, int]: ...

    async def review_case(
        self,
        *,
        case_id: UUID,
        status: ReviewStatus,
        note: str,
        reviewed_by: UUID,
    ) -> FraudReviewResult: ...


class FraudCaseRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def list_cases(
        self,
        *,
        page: int,
        page_size: int,
        status: FraudCaseStatus | None,
    ) -> tuple[list[FraudCase], int]:
        async with self._session_factory() as session:
            count_statement = select(func.count()).select_from(FraudCase)
            statement = select(FraudCase)
            if status is not None:
                count_statement = count_statement.where(FraudCase.status == status)
                statement = statement.where(FraudCase.status == status)
            total = await session.scalar(count_statement)
            statement = (
                statement.order_by(FraudCase.created_at.desc(), FraudCase.id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            rows = await session.execute(statement)
            return list(rows.scalars().all()), int(total or 0)

    async def get_detail(self, case_id: UUID) -> FraudCaseDetailData | None:
        async with self._session_factory() as session:
            return await self._get_detail(session, case_id)

    async def stats(self) -> dict[str, int]:
        async with self._session_factory() as session:
            statement = (
                select(FraudCase.status, func.count())
                .select_from(FraudCase)
                .group_by(FraudCase.status)
            )
            rows = await session.execute(statement)
            counts = {"pending": 0, "confirmed": 0, "dismissed": 0}
            for status, count in rows.all():
                key = str(status).lower()
                if key in counts:
                    counts[key] = int(count)
            return counts

    async def review_case(
        self,
        *,
        case_id: UUID,
        status: ReviewStatus,
        note: str,
        reviewed_by: UUID,
    ) -> FraudReviewResult:
        async with self._session_factory() as session:
            async with session.begin():
                statement = (
                    update(FraudCase)
                    .where(FraudCase.id == case_id, FraudCase.status == "PENDING")
                    .values(
                        status=status,
                        reviewed_by=reviewed_by,
                        reviewed_at=text("CURRENT_TIMESTAMP"),
                        note=note,
                        updated_at=text("CURRENT_TIMESTAMP"),
                    )
                    .returning(FraudCase.id)
                )
                result = await session.execute(statement)
                updated_id = result.scalar_one_or_none()
                if updated_id is not None:
                    detail = await self._get_detail(session, case_id)
                    if detail is None:
                        raise RuntimeError("FRAUD_CASE_DETAIL_UNAVAILABLE")
                    return FraudReviewResult(outcome="updated", detail=detail)

                existing = await session.scalar(
                    select(FraudCase).where(FraudCase.id == case_id)
                )
                if existing is None:
                    return FraudReviewResult(outcome="not_found")
                if (
                    existing.status == status
                    and existing.note == note
                    and existing.reviewed_by == reviewed_by
                ):
                    detail = await self._get_detail(session, case_id)
                    if detail is None:
                        raise RuntimeError("FRAUD_CASE_DETAIL_UNAVAILABLE")
                    return FraudReviewResult(outcome="idempotent", detail=detail)
                return FraudReviewResult(outcome="conflict")

    async def _get_detail(
        self,
        session: AsyncSession,
        case_id: UUID,
    ) -> FraudCaseDetailData | None:
        statement = (
            select(FraudCase, FraudScore)
            .join(FraudScore, FraudCase.fraud_score_id == FraudScore.id)
            .where(FraudCase.id == case_id)
        )
        row = (await session.execute(statement)).one_or_none()
        if row is None:
            return None
        case, score = row
        return FraudCaseDetailData(case=case, score=score)


def get_fraud_case_store(request: Request) -> FraudCaseStore:
    repository = getattr(request.app.state, "fraud_repository", None)
    if repository is None:
        raise RuntimeError("FRAUD_CASE_REPOSITORY_UNAVAILABLE")
    return cast(FraudCaseStore, repository)


def _summary_response(case: FraudCase) -> FraudCaseSummaryResponse:
    return FraudCaseSummaryResponse.model_validate(case)


def _detail_response(data: FraudCaseDetailData) -> FraudCaseDetailResponse:
    case = data.case
    score = data.score
    return FraudCaseDetailResponse(
        id=case.id,
        auction_id=case.auction_id,
        bidder_id=case.bidder_id,
        status=cast(FraudCaseStatus, case.status),
        score=case.score,
        reasons=case.reasons,
        model_version=case.model_version,
        created_at=case.created_at,
        flagged_at=case.flagged_at,
        stage=cast(Literal["realtime", "post_auction"], score.stage),
        features=score.features,
        threshold=score.threshold,
        mode=cast(Literal["rules", "model"] | None, score.mode),
        reviewed_by=case.reviewed_by,
        reviewed_at=case.reviewed_at,
        note=case.note,
    )


ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"description": "Invalid request"},
    401: {"description": "Unauthenticated"},
    403: {"description": "Forbidden"},
    404: {"description": "Not found"},
    409: {"description": "Conflict"},
}


@router.get(
    "/api/admin/fraud/cases",
    response_model=FraudCasePageResponse,
    response_model_exclude_none=True,
    operation_id="ai_get__api_admin_fraud_cases",
    responses=ERROR_RESPONSES,
)
async def list_fraud_cases(
    principal: Annotated[Principal, Depends(require_role("ADMIN"))],
    store: Annotated[FraudCaseStore, Depends(get_fraud_case_store)],
    status: Annotated[FraudCaseStatus | None, Query()] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(alias="pageSize", ge=1, le=100)] = 20,
) -> FraudCasePageResponse:
    del principal
    items, total = await store.list_cases(page=page, page_size=page_size, status=status)
    return FraudCasePageResponse(
        items=[_summary_response(case) for case in items],
        page=page,
        page_size=page_size,
        total=total,
    )


@router.get(
    "/api/admin/fraud/cases/stats",
    response_model=FraudCaseStatsResponse,
    operation_id="ai_get__api_admin_fraud_cases_stats",
    responses=ERROR_RESPONSES,
)
async def fraud_case_stats(
    principal: Annotated[Principal, Depends(require_role("ADMIN"))],
    store: Annotated[FraudCaseStore, Depends(get_fraud_case_store)],
) -> FraudCaseStatsResponse:
    del principal
    return FraudCaseStatsResponse.model_validate(await store.stats())


@router.get(
    "/api/admin/fraud/cases/{id}",
    response_model=FraudCaseDetailResponse,
    operation_id="ai_get__api_admin_fraud_cases_id",
    responses=ERROR_RESPONSES,
)
async def fraud_case_detail(
    id: UUID,
    principal: Annotated[Principal, Depends(require_role("ADMIN"))],
    store: Annotated[FraudCaseStore, Depends(get_fraud_case_store)],
) -> FraudCaseDetailResponse:
    del principal
    detail = await store.get_detail(id)
    if detail is None:
        raise HTTPException(status_code=404)
    return _detail_response(detail)


@router.patch(
    "/api/admin/fraud/cases/{id}",
    response_model=FraudCaseDetailResponse,
    operation_id="ai_patch__api_admin_fraud_cases_id",
    responses=ERROR_RESPONSES,
)
async def review_fraud_case(
    id: UUID,
    body: FraudCaseReviewRequest,
    principal: Annotated[Principal, Depends(require_role("ADMIN"))],
    store: Annotated[FraudCaseStore, Depends(get_fraud_case_store)],
) -> FraudCaseDetailResponse:
    result = await store.review_case(
        case_id=id,
        status=body.status,
        note=body.note,
        reviewed_by=principal.sub,
    )
    if result.outcome == "not_found":
        raise HTTPException(status_code=404)
    if result.outcome == "conflict":
        raise HTTPException(status_code=409)
    if result.detail is None:
        raise RuntimeError("FRAUD_CASE_REVIEW_DETAIL_UNAVAILABLE")
    return _detail_response(result.detail)
