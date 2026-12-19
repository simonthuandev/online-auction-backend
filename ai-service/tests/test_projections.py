import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.messaging.envelope import IntegrationEvent
from app.messaging.errors import PermanentMessageError
from app.projections.bootstrap import BootstrapRunner
from app.projections.models import AuctionProjection, BidProjection
from app.projections.repository import (
    ProjectionRepository,
    normalize_uuid,
    should_apply,
)
from app.projections.rest_client import (
    AuctionRestClient,
    ProductRestClient,
    SourceNotFoundError,
    SourceTimeoutError,
)


def event(
    name: str,
    *,
    version: int,
    auction_id: UUID,
    payload: dict[str, Any],
) -> IntegrationEvent:
    return IntegrationEvent(
        event_id=str(uuid4()),
        event_name=name,
        schema_version=1,
        occurred_at="2026-10-25T00:00:00Z",
        producer="auction",
        aggregate_id=str(auction_id),
        aggregate_version=version,
        correlation_id=str(uuid4()),
        payload=payload,
        demo=None,
    )


class FakeSession:
    def __init__(self) -> None:
        self.objects: dict[type[object], dict[UUID, object]] = {}

    async def get(self, model: type[object], key: UUID) -> object | None:
        return self.objects.get(model, {}).get(key)

    def add(self, value: object) -> None:
        if isinstance(value, AuctionProjection):
            self.objects.setdefault(AuctionProjection, {})[value.auction_id] = value
        elif isinstance(value, BidProjection):
            self.objects.setdefault(BidProjection, {})[value.bid_id] = value

    async def __aenter__(self) -> "FakeSession":
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None


def test_uuid_normalization_and_version_guard() -> None:
    raw = "550E8400-E29B-41D4-A716-446655440000"

    assert str(normalize_uuid(raw)) == "550e8400-e29b-41d4-a716-446655440000"
    assert should_apply(2, 3)
    assert not should_apply(3, 3)
    assert not should_apply(4, 3)

    with pytest.raises(PermanentMessageError, match="INVALID_UUID"):
        normalize_uuid("not-a-uuid")


def test_bid_before_started_creates_minimal_projection_and_bid() -> None:
    auction_id = uuid4()
    product_id = uuid4()
    bidder_id = uuid4()
    session = FakeSession()
    bid_event = event(
        "bid.placed",
        version=2,
        auction_id=auction_id,
        payload={
            "auctionId": str(auction_id),
            "productId": str(product_id),
            "newBidderId": str(bidder_id),
            "currentPrice": "100000",
            "bidTime": "2026-10-25T00:00:00Z",
        },
    )

    asyncio.run(
        ProjectionRepository().apply_event(
            cast(AsyncSession, session),
            bid_event,
        )
    )

    projection = session.objects[AuctionProjection][auction_id]
    assert isinstance(projection, AuctionProjection)
    assert projection.product_id == product_id
    assert projection.seller_id is None
    assert projection.status == "ACTIVE"
    assert projection.needs_enrichment is True
    assert projection.last_aggregate_version == 2
    bid = session.objects[BidProjection][UUID(bid_event.event_id)]
    assert isinstance(bid, BidProjection)
    assert bid.bidder_id == bidder_id
    assert bid.amount == Decimal("100000")


def test_started_event_does_not_move_ended_projection_backwards() -> None:
    auction_id = uuid4()
    session = FakeSession()
    existing = AuctionProjection(
        auction_id=auction_id,
        product_id=uuid4(),
        seller_id=None,
        status="ENDED",
        last_aggregate_version=3,
        needs_enrichment=True,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    session.objects[AuctionProjection] = {auction_id: existing}
    started = event(
        "auction.started",
        version=4,
        auction_id=auction_id,
        payload={
            "auctionId": str(auction_id),
            "productId": str(uuid4()),
            "sellerId": str(uuid4()),
            "startTime": "2026-10-25T00:00:00Z",
            "endTime": "2026-10-25T01:00:00Z",
        },
    )

    asyncio.run(
        ProjectionRepository().apply_event(
            cast(AsyncSession, session),
            started,
        )
    )

    assert existing.status == "ENDED"
    assert existing.last_aggregate_version == 4


def test_old_event_is_ignored_without_mutation() -> None:
    auction_id = uuid4()
    session = FakeSession()
    existing = AuctionProjection(
        auction_id=auction_id,
        product_id=uuid4(),
        status="ACTIVE",
        last_aggregate_version=5,
        needs_enrichment=False,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    session.objects[AuctionProjection] = {auction_id: existing}
    started = event(
        "auction.started",
        version=4,
        auction_id=auction_id,
        payload={
            "auctionId": str(auction_id),
            "productId": str(uuid4()),
            "sellerId": str(uuid4()),
            "startTime": "2026-10-25T00:00:00Z",
            "endTime": "2026-10-25T01:00:00Z",
        },
    )

    asyncio.run(
        ProjectionRepository().apply_event(
            cast(AsyncSession, session),
            started,
        )
    )

    assert existing.last_aggregate_version == 5
    assert existing.status == "ACTIVE"


def test_rest_snapshot_old_version_does_not_overwrite() -> None:
    auction_id = uuid4()
    session = FakeSession()
    existing = AuctionProjection(
        auction_id=auction_id,
        product_id=uuid4(),
        status="ENDED",
        last_aggregate_version=5,
        needs_enrichment=False,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    session.objects[AuctionProjection] = {auction_id: existing}

    asyncio.run(
        ProjectionRepository().upsert_rest_snapshot(
            cast(AsyncSession, session),
            {
                "id": str(auction_id),
                "version": 4,
                "status": "ACTIVE",
            },
        )
    )

    assert existing.status == "ENDED"
    assert existing.last_aggregate_version == 5


class FakeBegin:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *_args: object) -> None:
        return None


class FakeSessionFactory:
    def __init__(self) -> None:
        self.sessions: list[FakeSession] = []

    def __call__(self) -> FakeSession:
        session = FakeSession()
        session.begin = lambda: FakeBegin()  # type: ignore[attr-defined]
        self.sessions.append(session)
        return session


class FakeAuctionClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    async def list_auctions(
        self,
        *,
        status: str,
        sort: str,
        page: int,
        page_size: int,
        correlation_id: UUID,
    ) -> dict[str, Any]:
        del sort, page_size, correlation_id
        self.calls.append((status, page))
        items = [{"id": str(uuid4())}] if page == 1 else [{"id": str(uuid4())}]
        return {"items": items, "page": page, "pageSize": 2, "total": 3}

    async def list_bids(
        self,
        *,
        auction_id: UUID,
        page: int,
        page_size: int,
        correlation_id: UUID,
    ) -> dict[str, Any]:
        del auction_id, page, page_size, correlation_id
        return {"items": [], "page": 1, "pageSize": 2, "total": 0}


class FakeBootstrapRepository:
    def __init__(self) -> None:
        self.count = 0

    async def upsert_rest_snapshot(
        self,
        _session: AsyncSession,
        _snapshot: dict[str, Any],
    ) -> None:
        self.count += 1


def test_bootstrap_paginates_both_open_statuses() -> None:
    client = FakeAuctionClient()
    repository = FakeBootstrapRepository()
    factory = FakeSessionFactory()
    runner = BootstrapRunner(
        cast(async_sessionmaker[AsyncSession], factory),
        cast(AuctionRestClient, client),
        page_size=2,
        repository=cast(ProjectionRepository, repository),
    )

    count = asyncio.run(runner.run_once())

    assert count == 4
    assert repository.count == 4
    assert client.calls == [
        ("PENDING", 1),
        ("PENDING", 2),
        ("ACTIVE", 1),
        ("ACTIVE", 2),
    ]


def test_rest_client_success_not_found_and_timeout_retry() -> None:
    async def scenario() -> None:
        async def success(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/auctions"
            assert request.headers["x-correlation-id"]
            return httpx.Response(200, json={"items": [], "total": 0})

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(success),
        ) as client:
            auction_client = AuctionRestClient(
                "http://auction",
                timeout_seconds=1,
                retry_count=0,
                retry_backoff_seconds=0,
                client=client,
            )
            page = await auction_client.list_auctions(
                status="ACTIVE",
                sort="ending_soon",
                page=1,
                page_size=100,
                correlation_id=uuid4(),
            )
            assert page["total"] == 0

        attempts = 0

        async def timeout(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            raise httpx.ReadTimeout("timeout", request=request)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(timeout),
        ) as client:
            product_client = ProductRestClient(
                "http://product",
                timeout_seconds=1,
                retry_count=2,
                retry_backoff_seconds=0,
                client=client,
            )
            with pytest.raises(SourceTimeoutError):
                await product_client.get_category(uuid4(), correlation_id=uuid4())
        assert attempts == 3

        async def not_found(request: httpx.Request) -> httpx.Response:
            del request
            return httpx.Response(404)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(not_found),
        ) as client:
            product_client = ProductRestClient(
                "http://product",
                timeout_seconds=1,
                retry_count=2,
                retry_backoff_seconds=0,
                client=client,
            )
            with pytest.raises(SourceNotFoundError):
                await product_client.get_category(uuid4(), correlation_id=uuid4())

    asyncio.run(scenario())
