import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import Settings, sqlalchemy_database_url, validate_ai_database_url
from app.messaging.consumer import RabbitMQConsumer
from app.messaging.envelope import IntegrationEvent
from app.messaging.registry import EventHandlerRegistry
from app.migrate import upgrade
from app.projections.bootstrap import BootstrapRunner
from app.projections.enrichment import EnrichmentWorker
from app.projections.models import AuctionProjection, BidProjection
from app.projections.repository import ProjectionRepository
from app.projections.rest_client import (
    AuctionRestClient,
    ProductRestClient,
    SourceNotFoundError,
)

pytestmark = pytest.mark.integration

DATABASE_URL = os.environ.get("AI_TEST_DATABASE_URL")


def _event(
    name: str,
    *,
    event_id: UUID,
    auction_id: UUID,
    version: int,
    payload: dict[str, Any],
) -> IntegrationEvent:
    return IntegrationEvent(
        event_id=str(event_id),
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


def _session_factory(
    database_url: str,
) -> tuple[
    async_sessionmaker[AsyncSession],
    Any,
]:
    engine = create_async_engine(sqlalchemy_database_url(database_url))
    return async_sessionmaker(engine, expire_on_commit=False), engine


async def _cleanup(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    auction_ids: list[UUID],
    queue_name: str | None = None,
) -> None:
    async with session_factory() as session:
        async with session.begin():
            await session.execute(
                delete(BidProjection).where(BidProjection.auction_id.in_(auction_ids))
            )
            await session.execute(
                delete(AuctionProjection).where(AuctionProjection.auction_id.in_(auction_ids))
            )
            if queue_name is not None:
                await session.execute(
                    text('DELETE FROM "ProcessedEvent" WHERE "consumerName" = :queue_name'),
                    {"queue_name": queue_name},
                )


@pytest.mark.skipif(not DATABASE_URL, reason="set AI_TEST_DATABASE_URL")
def test_event_dedup_out_of_order_and_late_started() -> None:
    async def scenario() -> None:
        assert DATABASE_URL is not None
        database_url = validate_ai_database_url(DATABASE_URL)
        upgrade(database_url)
        session_factory, engine = _session_factory(database_url)
        auction_id = uuid4()
        run_id = uuid4()
        product_id = uuid4()
        bidder_id = uuid4()
        bid = _event(
            "bid.placed",
            event_id=run_id,
            auction_id=auction_id,
            version=2,
            payload={
                "auctionId": str(auction_id),
                "productId": str(product_id),
                "newBidderId": str(bidder_id),
                "currentPrice": "100000",
                "bidTime": "2026-10-25T00:00:00Z",
            },
        )
        started = _event(
            "auction.started",
            event_id=uuid4(),
            auction_id=auction_id,
            version=1,
            payload={
                "auctionId": str(auction_id),
                "productId": str(product_id),
                "sellerId": str(uuid4()),
                "startTime": "2026-10-25T00:00:00Z",
                "endTime": "2026-10-25T01:00:00Z",
            },
        )
        late_started = _event(
            "auction.started",
            event_id=uuid4(),
            auction_id=auction_id,
            version=4,
            payload={
                "auctionId": str(auction_id),
                "productId": str(product_id),
                "sellerId": str(uuid4()),
                "startTime": "2026-10-25T00:00:00Z",
                "endTime": "2026-10-25T01:00:00Z",
            },
        )
        ended = _event(
            "auction.ended",
            event_id=uuid4(),
            auction_id=auction_id,
            version=3,
            payload={
                "auctionId": str(auction_id),
                "productId": str(product_id),
                "sellerId": str(uuid4()),
                "winnerId": None,
                "finalPrice": None,
                "endedAt": "2026-10-25T01:00:00Z",
            },
        )
        try:
            repository = ProjectionRepository()
            async with session_factory() as session:
                async with session.begin():
                    await repository.apply_event(session, bid)
                    await repository.apply_event(session, bid)
                    await repository.apply_event(session, started)
                    await repository.apply_event(session, ended)
                    await repository.apply_event(session, late_started)

            async with session_factory() as session:
                projection = await session.get(AuctionProjection, auction_id)
                count = await session.scalar(
                    select(func.count())
                    .select_from(BidProjection)
                    .where(BidProjection.auction_id == auction_id)
                )
            assert projection is not None
            assert projection.status == "ENDED"
            assert projection.last_aggregate_version == 4
            assert count == 1
        finally:
            await _cleanup(session_factory, auction_ids=[auction_id])
            await engine.dispose()

    asyncio.run(scenario())


@pytest.mark.skipif(not DATABASE_URL, reason="set AI_TEST_DATABASE_URL")
def test_handler_failure_rolls_back_processed_event_and_projection() -> None:
    async def scenario() -> None:
        assert DATABASE_URL is not None
        database_url = validate_ai_database_url(DATABASE_URL)
        upgrade(database_url)
        session_factory, engine = _session_factory(database_url)
        auction_id = uuid4()
        run_id = uuid4()
        queue_name = f"queue.ai.events.test.{run_id}"
        settings = Settings(
            ai_database_url=database_url,
            jwt_public_key_path=Path("unused"),
            jwt_issuer="online-auction",
            jwt_audience="online-auction-api",
            ai_environment="test",
            ai_consumer_queue=queue_name,
        )
        registry = EventHandlerRegistry()

        async def failing_handler(session: AsyncSession, event: IntegrationEvent) -> None:
            await ProjectionRepository().apply_event(session, event)
            raise RuntimeError("deliberate rollback")

        registry.register("bid.placed", failing_handler)
        consumer = RabbitMQConsumer(settings, registry, session_factory)
        bid = _event(
            "bid.placed",
            event_id=run_id,
            auction_id=auction_id,
            version=1,
            payload={
                "auctionId": str(auction_id),
                "productId": str(uuid4()),
                "newBidderId": str(uuid4()),
                "currentPrice": "100000",
                "bidTime": "2026-10-25T00:00:00Z",
            },
        )
        try:
            with pytest.raises(RuntimeError, match="deliberate rollback"):
                await consumer._handle_event(bid)
            async with session_factory() as session:
                projection = await session.get(AuctionProjection, auction_id)
                processed = await session.scalar(
                    text(
                        'SELECT COUNT(*) FROM "ProcessedEvent" WHERE "consumerName" = :queue_name'
                    ),
                    {"queue_name": queue_name},
                )
            assert projection is None
            assert processed == 0
        finally:
            await _cleanup(
                session_factory,
                auction_ids=[auction_id],
                queue_name=queue_name,
            )
            await engine.dispose()

    asyncio.run(scenario())


class FakeProductClient:
    def __init__(self, category_id: UUID | None) -> None:
        self.category_id = category_id

    async def get_category(
        self,
        product_id: UUID,
        *,
        correlation_id: UUID,
    ) -> UUID:
        del product_id, correlation_id
        if self.category_id is None:
            raise SourceNotFoundError("not found")
        return self.category_id


@pytest.mark.skipif(not DATABASE_URL, reason="set AI_TEST_DATABASE_URL")
def test_category_enrichment_and_not_found_retry_behavior() -> None:
    async def scenario() -> None:
        assert DATABASE_URL is not None
        database_url = validate_ai_database_url(DATABASE_URL)
        upgrade(database_url)
        session_factory, engine = _session_factory(database_url)
        auction_id = uuid4()
        product_id = uuid4()
        category_id = uuid4()
        missing_auction_id = uuid4()
        try:
            async with session_factory() as session:
                async with session.begin():
                    session.add(
                        AuctionProjection(
                            auction_id=auction_id,
                            product_id=product_id,
                            status="ACTIVE",
                            last_aggregate_version=1,
                            needs_enrichment=True,
                            created_at=datetime.now(UTC),
                            updated_at=datetime.now(UTC),
                        )
                    )
            worker = EnrichmentWorker(
                session_factory,
                cast(ProductRestClient, FakeProductClient(category_id)),
                cache_ttl_seconds=60,
                max_per_cycle=20,
            )
            assert await worker.run_once() == 1
            async with session_factory() as session:
                projection = await session.get(AuctionProjection, auction_id)
            assert projection is not None
            assert projection.category_id == category_id
            assert projection.needs_enrichment is False

            async with session_factory() as session:
                async with session.begin():
                    session.add(
                        AuctionProjection(
                            auction_id=missing_auction_id,
                            product_id=uuid4(),
                            status="ACTIVE",
                            last_aggregate_version=1,
                            needs_enrichment=True,
                            created_at=datetime.now(UTC),
                            updated_at=datetime.now(UTC),
                        )
                    )
            missing_worker = EnrichmentWorker(
                session_factory,
                cast(ProductRestClient, FakeProductClient(None)),
                cache_ttl_seconds=60,
                max_per_cycle=20,
            )
            assert await missing_worker.run_once() == 0
        finally:
            await _cleanup(
                session_factory,
                auction_ids=[auction_id, missing_auction_id],
            )
            await engine.dispose()

    asyncio.run(scenario())


class FakeAuctionClient:
    def __init__(self, auction_id: UUID) -> None:
        self.auction_id = auction_id

    async def list_auctions(
        self,
        *,
        status: str,
        sort: str,
        page: int,
        page_size: int,
        correlation_id: UUID,
    ) -> dict[str, Any]:
        del sort, page, page_size, correlation_id
        return {
            "items": [
                {
                    "id": str(self.auction_id),
                    "productId": str(uuid4()),
                    "sellerId": str(uuid4()),
                    "categoryId": None,
                    "startingPrice": "100000",
                    "currentPrice": "100000",
                    "bidIncrement": "1000",
                    "currency": "VND",
                    "startTime": "2026-10-25T00:00:00Z",
                    "endTime": "2026-10-25T01:00:00Z",
                    "status": status,
                    "version": 1,
                    "leadingBidderId": None,
                    "winnerId": None,
                    "finalPrice": None,
                }
            ],
            "page": 1,
            "pageSize": 100,
            "total": 1,
        }

    async def list_bids(
        self,
        *,
        auction_id: UUID,
        page: int,
        page_size: int,
        correlation_id: UUID,
    ) -> dict[str, Any]:
        del auction_id, page, page_size, correlation_id
        return {"items": [], "page": 1, "pageSize": 100, "total": 0}


@pytest.mark.skipif(not DATABASE_URL, reason="set AI_TEST_DATABASE_URL")
def test_bootstrap_repeated_run_is_idempotent() -> None:
    async def scenario() -> None:
        assert DATABASE_URL is not None
        database_url = validate_ai_database_url(DATABASE_URL)
        upgrade(database_url)
        session_factory, engine = _session_factory(database_url)
        auction_id = uuid4()
        try:
            runner = BootstrapRunner(
                session_factory,
                cast(AuctionRestClient, FakeAuctionClient(auction_id)),
                page_size=100,
            )
            await runner.run_once()
            await runner.run_once()
            async with session_factory() as session:
                count = await session.scalar(
                    select(func.count())
                    .select_from(AuctionProjection)
                    .where(AuctionProjection.auction_id == auction_id)
                )
            assert count == 1
        finally:
            await _cleanup(session_factory, auction_ids=[auction_id])
            await engine.dispose()

    asyncio.run(scenario())
