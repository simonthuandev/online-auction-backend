"""Opt-in F15 PostgreSQL integration checks for realtime fraud scoring."""

import asyncio
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import Settings, sqlalchemy_database_url, validate_ai_database_url
from app.fraud.features import FEATURE_NAMES
from app.fraud.models import FraudScore
from app.fraud.realtime import RULES_MODEL_VERSION, register_realtime_fraud_handlers
from app.messaging.consumer import RabbitMQConsumer
from app.messaging.envelope import IntegrationEvent
from app.messaging.registry import EventHandlerRegistry
from app.migrate import upgrade
from app.projections.handlers import register_projection_handlers
from app.projections.models import AuctionProjection, BidProjection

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


@pytest.mark.skipif(not DATABASE_URL, reason="set AI_TEST_DATABASE_URL")
def test_realtime_scoring_persists_jsonb_dedupes_and_rolls_back() -> None:
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def scenario() -> None:
        assert DATABASE_URL is not None
        database_url = validate_ai_database_url(DATABASE_URL)
        upgrade(database_url)

        engine = create_async_engine(sqlalchemy_database_url(database_url))
        session_factory = async_sessionmaker(engine, expire_on_commit=False)

        auction_id = uuid4()
        product_id = uuid4()
        seller_id = uuid4()
        bidder_id = uuid4()
        started_id = uuid4()
        bid_id = uuid4()
        rollback_bid_id = uuid4()
        queue_name = f"queue.ai.events.f15.{uuid4().hex}"

        settings = Settings(
            ai_database_url=database_url,
            jwt_public_key_path=Path("unused"),
            jwt_issuer="online-auction",
            jwt_audience="online-auction-api",
            ai_environment="test",
            ai_consumer_queue=queue_name,
        )
        registry = EventHandlerRegistry()
        register_projection_handlers(registry)
        register_realtime_fraud_handlers(registry, settings)
        consumer = RabbitMQConsumer(settings, registry, session_factory)

        start_time = datetime(2026, 10, 25, 0, 0, tzinfo=UTC)
        end_time = start_time + timedelta(hours=1)
        bid_time = start_time + timedelta(minutes=15)

        started_event = _event(
            "auction.started",
            event_id=started_id,
            auction_id=auction_id,
            version=1,
            payload={
                "auctionId": str(auction_id),
                "productId": str(product_id),
                "sellerId": str(seller_id),
                "startTime": start_time.isoformat(),
                "endTime": end_time.isoformat(),
            },
        )
        bid_event = _event(
            "bid.placed",
            event_id=bid_id,
            auction_id=auction_id,
            version=2,
            payload={
                "auctionId": str(auction_id),
                "productId": str(product_id),
                "productTitle": "Camera",
                "newBidderId": str(bidder_id),
                "previousBidderId": None,
                "currentPrice": "120000",
                "currency": "VND",
                "bidTime": bid_time.isoformat(),
            },
        )
        rollback_bid_event = _event(
            "bid.placed",
            event_id=rollback_bid_id,
            auction_id=auction_id,
            version=3,
            payload={
                "auctionId": str(auction_id),
                "productId": str(product_id),
                "productTitle": "Camera",
                "newBidderId": str(uuid4()),
                "previousBidderId": str(bidder_id),
                "currentPrice": "130000",
                "currency": "VND",
                "bidTime": (bid_time + timedelta(minutes=5)).isoformat(),
            },
        )

        try:
            await consumer._handle_event(started_event)
            await consumer._handle_event(bid_event)
            # Duplicate delivery -> ProcessedEvent blocks second processing; FraudScore stays 1.
            await consumer._handle_event(bid_event)

            async with session_factory() as session:
                col_types = (
                    await session.execute(
                        text(
                            'SELECT pg_typeof("features")::text, pg_typeof("reasons")::text '
                            'FROM "FraudScore" WHERE "sourceEventId" = :ev'
                        ),
                        {"ev": str(bid_id)},
                    )
                ).one()
                assert col_types == ("jsonb", "jsonb")

                score_rows = (
                    (
                        await session.execute(
                            select(FraudScore).where(FraudScore.auction_id == auction_id)
                        )
                    )
                    .scalars()
                    .all()
                )
                assert len(score_rows) == 1
                saved = score_rows[0]
                assert saved.source_event_id == bid_id
                assert saved.bidder_id == bidder_id
                assert saved.stage == "realtime"
                assert saved.model_version == RULES_MODEL_VERSION
                assert set(saved.features.keys()) == set(FEATURE_NAMES)

            # Inject a downstream failure -> ProcessedEvent, BidProjection, and FraudScore roll back.
            async def failing_downstream(
                _session: AsyncSession,
                _event: IntegrationEvent,
            ) -> None:
                raise RuntimeError("deliberate post-score failure")

            registry.register("bid.placed", failing_downstream)
            with pytest.raises(RuntimeError, match="deliberate post-score failure"):
                await consumer._handle_event(rollback_bid_event)

            async with session_factory() as session:
                score_count = await session.scalar(
                    select(func.count())
                    .select_from(FraudScore)
                    .where(FraudScore.source_event_id == rollback_bid_id)
                )
                bid_count = await session.scalar(
                    select(func.count())
                    .select_from(BidProjection)
                    .where(BidProjection.bid_id == rollback_bid_id)
                )
                processed_count = await session.scalar(
                    text(
                        'SELECT COUNT(*) FROM "ProcessedEvent" '
                        'WHERE "consumerName" = :q AND "eventId" = CAST(:ev AS UUID)'
                    ),
                    {"q": queue_name, "ev": str(rollback_bid_id)},
                )
            assert score_count == 0
            assert bid_count == 0
            assert processed_count == 0
        finally:
            async with session_factory() as session, session.begin():
                await session.execute(
                    delete(FraudScore).where(FraudScore.auction_id == auction_id)
                )
                await session.execute(
                    delete(BidProjection).where(BidProjection.auction_id == auction_id)
                )
                await session.execute(
                    delete(AuctionProjection).where(AuctionProjection.auction_id == auction_id)
                )
                await session.execute(
                    text('DELETE FROM "ProcessedEvent" WHERE "consumerName" = :q'),
                    {"q": queue_name},
                )
            await engine.dispose()

    asyncio.run(scenario())
