from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import jwt
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.fraud.models import FraudCase, FraudScore
from app.fraud.routes import (
    FraudCaseDetailData,
    FraudCaseStatus,
    FraudReviewResult,
    ReviewStatus,
)
from app.main import create_app

ADMIN_ID = UUID("10000000-0000-4000-8000-000000000001")
CASE_ID = UUID("10000000-0000-4000-8000-000000000010")


def _token(private_key: str, role: str) -> str:
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "sub": str(ADMIN_ID),
            "role": role,
            "type": "access",
            "iss": "online-auction",
            "aud": "online-auction-api",
            "iat": now,
            "exp": now + timedelta(minutes=5),
        },
        private_key,
        algorithm="RS256",
    )


def _case(
    *,
    status: FraudCaseStatus = "PENDING",
    reviewed_by: UUID | None = None,
    reviewed_at: datetime | None = None,
    note: str | None = None,
) -> FraudCase:
    score_id = uuid4()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return FraudCase(
        id=CASE_ID,
        fraud_score_id=score_id,
        auction_id=UUID("10000000-0000-4000-8000-000000000002"),
        bidder_id=UUID("10000000-0000-4000-8000-000000000003"),
        status=status,
        score=0.75,
        reasons=["high_bidding_ratio"],
        model_version="rules-v1",
        flagged_at=now,
        reviewed_by=reviewed_by,
        reviewed_at=reviewed_at,
        note=note,
        created_at=now,
        updated_at=now,
    )


def _detail(case: FraudCase) -> FraudCaseDetailData:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    score = FraudScore(
        id=case.fraud_score_id or uuid4(),
        source_event_id=uuid4(),
        auction_id=case.auction_id,
        bidder_id=case.bidder_id,
        stage="post_auction",
        score=0.75,
        flagged=True,
        reasons=["high_bidding_ratio"],
        features={
            "successive_outbidding": None,
            "auction_bids": 3.0,
        },
        model_version="rules-v1",
        threshold=2 / 3,
        mode="rules",
        scored_at=now,
        created_at=now,
    )
    return FraudCaseDetailData(case=case, score=score)


class FakeStore:
    def __init__(self, *, detail: FraudCaseDetailData | None = None) -> None:
        self.detail = detail or _detail(_case())
        self.review_result = FraudReviewResult(outcome="updated", detail=self.detail)
        self.list_call: tuple[int, int, FraudCaseStatus | None] | None = None
        self.review_call: tuple[UUID, ReviewStatus, str, UUID] | None = None

    async def list_cases(
        self,
        *,
        page: int,
        page_size: int,
        status: FraudCaseStatus | None,
    ) -> tuple[list[FraudCase], int]:
        self.list_call = (page, page_size, status)
        return [self.detail.case], 7

    async def get_detail(self, case_id: UUID) -> FraudCaseDetailData | None:
        assert case_id == CASE_ID
        return self.detail

    async def stats(self) -> dict[str, int]:
        return {"pending": 2, "confirmed": 1, "dismissed": 3}

    async def review_case(
        self,
        *,
        case_id: UUID,
        status: ReviewStatus,
        note: str,
        reviewed_by: UUID,
    ) -> FraudReviewResult:
        self.review_call = (case_id, status, note, reviewed_by)
        return self.review_result


def _client(
    settings: Settings,
    store: FakeStore,
) -> tuple[TestClient, Any]:
    application = create_app(lambda: settings)
    application.state.fraud_repository = store
    return TestClient(application), application


@pytest.mark.parametrize(
    ("method", "url", "body"),
    [
        ("GET", "/api/admin/fraud/cases", None),
        ("GET", "/api/admin/fraud/cases/stats", None),
        ("GET", f"/api/admin/fraud/cases/{CASE_ID}", None),
        (
            "PATCH",
            f"/api/admin/fraud/cases/{CASE_ID}",
            {"status": "CONFIRMED", "note": "Reviewed"},
        ),
    ],
)
@pytest.mark.parametrize(
    ("role", "status"),
    [
        (None, 401),
        ("bad", 401),
        ("USER", 403),
        ("SELLER", 403),
        ("ADMIN", 200),
    ],
)
def test_admin_role_matrix_for_all_routes(
    settings: Settings,
    key_pair: tuple[str, str, object],
    method: str,
    url: str,
    body: dict[str, str] | None,
    role: str | None,
    status: int,
) -> None:
    store = FakeStore()
    client, _ = _client(settings, store)
    headers: dict[str, str] = {}
    if role == "bad":
        headers["Authorization"] = "Bearer not-a-token"
    elif role is not None:
        headers["Authorization"] = f"Bearer {_token(key_pair[0], role)}"

    with client:
        response = client.request(method, url, json=body, headers=headers)

    assert response.status_code == status
    if status == 401:
        assert response.json()["code"] == "UNAUTHORIZED"
    elif status == 403:
        assert response.json()["code"] == "FORBIDDEN"


def test_list_paginates_filters_and_returns_task_fields(
    settings: Settings,
    key_pair: tuple[str, str, object],
) -> None:
    store = FakeStore()
    client, _ = _client(settings, store)
    headers = {"Authorization": f"Bearer {_token(key_pair[0], 'ADMIN')}"}

    with client:
        response = client.get(
            "/api/admin/fraud/cases",
            params={"status": "PENDING", "page": "2", "pageSize": "1"},
            headers=headers,
        )

    assert response.status_code == 200
    assert store.list_call == (2, 1, "PENDING")
    assert response.json() == {
        "items": [
            {
                "id": str(CASE_ID),
                "auctionId": "10000000-0000-4000-8000-000000000002",
                "bidderId": "10000000-0000-4000-8000-000000000003",
                "status": "PENDING",
                "score": 0.75,
                "reasons": ["high_bidding_ratio"],
                "modelVersion": "rules-v1",
                "createdAt": "2026-01-01T00:00:00Z",
                "flaggedAt": "2026-01-01T00:00:00Z",
            }
        ],
        "page": 2,
        "pageSize": 1,
        "total": 7,
    }


@pytest.mark.parametrize(
    "url",
    [
        "/api/admin/fraud/cases?status=UNKNOWN",
        "/api/admin/fraud/cases?page=0",
        "/api/admin/fraud/cases?pageSize=101",
        "/api/admin/fraud/cases/not-a-uuid",
    ],
)
def test_invalid_fraud_query_or_id_returns_400(
    settings: Settings,
    key_pair: tuple[str, str, object],
    url: str,
) -> None:
    client, _ = _client(settings, FakeStore())
    headers = {"Authorization": f"Bearer {_token(key_pair[0], 'ADMIN')}"}
    with client:
        response = client.get(url, headers=headers)
    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_REQUEST"


def test_stats_route_is_not_consumed_by_detail_route(
    settings: Settings,
    key_pair: tuple[str, str, object],
) -> None:
    client, _ = _client(settings, FakeStore())
    headers = {"Authorization": f"Bearer {_token(key_pair[0], 'ADMIN')}"}
    with client:
        response = client.get("/api/admin/fraud/cases/stats", headers=headers)
    assert response.status_code == 200
    assert response.json() == {"pending": 2, "confirmed": 1, "dismissed": 3}


def test_detail_returns_score_features_and_null_missing_feature(
    settings: Settings,
    key_pair: tuple[str, str, object],
) -> None:
    client, _ = _client(settings, FakeStore())
    headers = {"Authorization": f"Bearer {_token(key_pair[0], 'ADMIN')}"}
    with client:
        response = client.get(f"/api/admin/fraud/cases/{CASE_ID}", headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body["features"] == {
        "successive_outbidding": None,
        "auction_bids": 3.0,
    }
    assert body["stage"] == "post_auction"
    assert body["threshold"] == 2 / 3
    assert body["mode"] == "rules"
    assert body["reviewedBy"] is None
    assert body["reviewedAt"] is None
    assert body["note"] is None


def test_detail_missing_case_returns_404(
    settings: Settings,
    key_pair: tuple[str, str, object],
) -> None:
    store = FakeStore()
    store.detail = None
    client, _ = _client(settings, store)
    headers = {"Authorization": f"Bearer {_token(key_pair[0], 'ADMIN')}"}
    with client:
        response = client.get(f"/api/admin/fraud/cases/{CASE_ID}", headers=headers)
    assert response.status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"status": "PENDING", "note": "Reviewed"},
        {"status": "UNKNOWN", "note": "Reviewed"},
        {"status": "CONFIRMED"},
        {"status": "CONFIRMED", "note": "   "},
        {"status": "CONFIRMED", "note": "x" * 501},
        {"status": "CONFIRMED", "note": "Reviewed", "reviewedBy": str(ADMIN_ID)},
    ],
)
def test_patch_rejects_invalid_contract(
    settings: Settings,
    key_pair: tuple[str, str, object],
    body: dict[str, str],
) -> None:
    client, _ = _client(settings, FakeStore())
    headers = {"Authorization": f"Bearer {_token(key_pair[0], 'ADMIN')}"}
    with client:
        response = client.patch(
            f"/api/admin/fraud/cases/{CASE_ID}",
            json=body,
            headers=headers,
        )
    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_REQUEST"


def test_patch_uses_jwt_sub_and_trims_note(
    settings: Settings,
    key_pair: tuple[str, str, object],
) -> None:
    store = FakeStore()
    client, _ = _client(settings, store)
    headers = {"Authorization": f"Bearer {_token(key_pair[0], 'ADMIN')}"}
    with client:
        response = client.patch(
            f"/api/admin/fraud/cases/{CASE_ID}",
            json={"status": "CONFIRMED", "note": "  Reviewed  "},
            headers=headers,
        )
    assert response.status_code == 200
    assert store.review_call == (CASE_ID, "CONFIRMED", "Reviewed", ADMIN_ID)


@pytest.mark.parametrize(
    ("outcome", "status"),
    [
        ("idempotent", 200),
        ("conflict", 409),
        ("not_found", 404),
    ],
)
def test_patch_maps_repository_outcomes(
    settings: Settings,
    key_pair: tuple[str, str, object],
    outcome: str,
    status: int,
) -> None:
    store = FakeStore()
    store.review_result = FraudReviewResult(
        outcome=outcome,
        detail=store.detail if outcome == "idempotent" else None,
    )
    client, _ = _client(settings, store)
    headers = {"Authorization": f"Bearer {_token(key_pair[0], 'ADMIN')}"}
    with client:
        response = client.patch(
            f"/api/admin/fraud/cases/{CASE_ID}",
            json={"status": "DISMISSED", "note": "Reviewed"},
            headers=headers,
        )
    assert response.status_code == status


def test_openapi_operation_ids_match_platform_contract(settings: Settings) -> None:
    application = create_app(lambda: settings)
    schema = application.openapi()
    assert (
        schema["paths"]["/api/admin/fraud/cases"]["get"]["operationId"]
        == "ai_get__api_admin_fraud_cases"
    )
    assert (
        schema["paths"]["/api/admin/fraud/cases/stats"]["get"]["operationId"]
        == "ai_get__api_admin_fraud_cases_stats"
    )
    assert (
        schema["paths"]["/api/admin/fraud/cases/{id}"]["get"]["operationId"]
        == "ai_get__api_admin_fraud_cases_id"
    )
    assert (
        schema["paths"]["/api/admin/fraud/cases/{id}"]["patch"]["operationId"]
        == "ai_patch__api_admin_fraud_cases_id"
    )
