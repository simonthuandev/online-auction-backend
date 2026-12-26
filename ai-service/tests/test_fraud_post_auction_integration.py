"""Opt-in PostgreSQL F17 post-auction fraud integration checks."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings, sqlalchemy_database_url, validate_ai_database_url
from app.fraud.features import extract_runtime_features
from app.fraud.models import FraudCase, FraudScore
from app.fraud.post_auction import register_post_auction_fraud_handlers
from app.fraud.realtime import score_features
from app.messaging.consumer import RabbitMQConsumer
from app.messaging.envelope import IntegrationEvent
from app.messaging.registry import EventHandlerRegistry
from app.migrate import upgrade
from app.projections.handlers import register_projection_handlers
from app.projections.models import AuctionProjection, BidProjection

pytestmark = pytest.mark.integration

DATABASE_URL = os.environ.get("AI_TEST_DATABASE_URL")


def _ended_event(
    *,
    event_id: UUID,
    auction_id: UUID,
    seller_id: UUID,
    bidder_id: UUID,
    ended_at: datetime,
) -> IntegrationEvent:
    return IntegrationEvent(
        event_id=str(event_id),
        event_name="auction.ended",
        schema_version=1,
        occurred_at=ended_at.isoformat().replace("+00:00", "Z"),
        producer="auction",
        aggregate_id=str(auction_id),
        aggregate_version=2,
        correlation_id=str(uuid4()),
        payload={
            "auctionId": str(auction_id),
            "productId": str(uuid4()),
            "productTitle": "Post-auction integration",
            "productThumbnail": None,
            "sellerId": str(seller_id),
            "winnerId": str(bidder_id),
            "finalPrice": "160000",
            "currency": "VND",
            "endedAt": ended_at.isoformat().replace("+00:00", "Z"),
        },
        demo=None,
    )


@pytest.mark.skipif(not DATABASE_URL, reason="set AI_TEST_DATABASE_URL")
def test_post_auction_persists_case_outbox_and_dedupes() -> None:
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
        event_id = uuid4()
        queue_name = f"queue.ai.events.f17.{uuid4().hex}"
        history_ids: list[UUID] = []
        start = datetime(2026, 10, 25, 10, 0, tzinfo=UTC)
        ended_at = start + timedelta(hours=1)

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
        post_scorer = register_post_auction_fraud_handlers(registry, settings)
        consumer = RabbitMQConsumer(settings, registry, session_factory)
        event = _ended_event(
            event_id=event_id,
            auction_id=auction_id,
            seller_id=seller_id,
            bidder_id=bidder_id,
            ended_at=ended_at,
        )

        try:
            async with session_factory() as session, session.begin():
                session.add(
                    AuctionProjection(
                        auction_id=auction_id,
                        product_id=product_id,
                        seller_id=seller_id,
                        status="ACTIVE",
                        start_time=start,
                        end_time=start + timedelta(hours=1),
                        starting_price=Decimal("100000"),
                        last_aggregate_version=1,
                        needs_enrichment=False,
                        created_at=start,
                        updated_at=start,
                    )
                )
                for index in range(6):
                    session.add(
                        BidProjection(
                            bid_id=uuid4(),
                            auction_id=auction_id,
                            bidder_id=bidder_id,
                            amount=Decimal(150000 + index * 1000),
                            occurred_at=start + timedelta(minutes=10 + index * 5),
                            aggregate_version=index + 1,
                            created_at=start,
                        )
                    )
                for index in range(10):
                    history_start = start - timedelta(days=index + 2)
                    history_id = uuid4()
                    history_ids.append(history_id)
                    session.add(
                        AuctionProjection(
                            auction_id=history_id,
                            product_id=uuid4(),
                            seller_id=seller_id,
                            status="ENDED",
                            start_time=history_start,
                            end_time=history_start + timedelta(hours=1),
                            starting_price=Decimal("100000"),
                            winner_id=uuid4(),
                            ended_at=history_start + timedelta(hours=1),
                            last_aggregate_version=2,
                            needs_enrichment=False,
                            created_at=history_start,
                            updated_at=history_start + timedelta(hours=1),
                        )
                    )
                    session.add(
                        BidProjection(
                            bid_id=uuid4(),
                            auction_id=history_id,
                            bidder_id=bidder_id,
                            amount=Decimal("150000"),
                            occurred_at=history_start + timedelta(minutes=30),
                            aggregate_version=1,
                            created_at=history_start,
                        )
                    )

            async with session_factory() as session:
                (
                    auction_meta,
                    bids,
                    bidder_history,
                    category_peers,
                ) = await post_scorer._realtime_scorer.load_scoring_context(
                    session,
                    auction_id=auction_id,
                    bidder_id=bidder_id,
                    bid_time=ended_at,
                )
                feature_result = extract_runtime_features(
                    auction=auction_meta,
                    bidder_id=str(bidder_id),
                    stage="post_auction",
                    as_of=ended_at,
                    bids=bids,
                    bidder_history=bidder_history,
                    history_is_complete=True,
                    category_peer_auctions=category_peers,
                )
                offline_decision = score_features(
                    feature_result,
                    post_scorer.artifact,
                    rule_config=post_scorer.rule_config,
                )

            await consumer._handle_event(event)
            await consumer._handle_event(event)

            async with session_factory() as session:
                score_count = await session.scalar(
                    select(func.count())
                    .select_from(FraudScore)
                    .where(FraudScore.source_event_id == event_id)
                )
                case_count = await session.scalar(
                    select(func.count())
                    .select_from(FraudCase)
                    .where(
                        FraudCase.auction_id == auction_id,
                        FraudCase.bidder_id == bidder_id,
                    )
                )
                outbox_count = await session.scalar(
                    text(
                        'SELECT COUNT(*) FROM "OutboxEvent" '
                        'WHERE "aggregateId" = ('
                        'SELECT "id" FROM "FraudCase" '
                        'WHERE "auctionId" = :auction_id AND "bidderId" = :bidder_id'
                        ")"
                    ),
                    {"auction_id": str(auction_id), "bidder_id": str(bidder_id)},
                )
                jsonb_types = (
                    await session.execute(
                        text(
                            'SELECT pg_typeof("features")::text, pg_typeof("reasons")::text '
                            'FROM "FraudScore" WHERE "sourceEventId" = :ev'
                        ),
                        {"ev": str(event_id)},
                    )
                ).one()
                persisted_score = (
                    await session.execute(
                        select(FraudScore).where(FraudScore.source_event_id == event_id)
                    )
                ).scalar_one()
                envelope = (
                    await session.execute(
                        text(
                            'SELECT envelope FROM "OutboxEvent" '
                            'WHERE "aggregateId" = ('
                            'SELECT "id" FROM "FraudCase" '
                            'WHERE "auctionId" = :auction_id AND "bidderId" = :bidder_id'
                            ")"
                        ),
                        {"auction_id": str(auction_id), "bidder_id": str(bidder_id)},
                    )
                ).scalar_one()

            assert score_count == 1
            assert case_count == 1
            assert persisted_score.score == offline_decision.score
            assert persisted_score.flagged == offline_decision.flagged
            assert persisted_score.model_version == offline_decision.model_version
            assert persisted_score.threshold == offline_decision.threshold
            assert persisted_score.mode == offline_decision.mode
            assert outbox_count == 1
            assert jsonb_types == ("jsonb", "jsonb")
            envelope_dict: dict[str, Any]
            if isinstance(envelope, str):
                envelope_dict = json.loads(envelope)
            else:
                envelope_dict = envelope
            assert envelope_dict["payload"]["caseId"]
            assert envelope_dict["aggregateVersion"] == 1
        finally:
            async with session_factory() as session, session.begin():
                await session.execute(
                    text(
                        'DELETE FROM "OutboxEvent" WHERE "aggregateId" IN '
                        '(SELECT "id" FROM "FraudCase" '
                        'WHERE "auctionId" = :auction_id)'
                    ),
                    {"auction_id": str(auction_id)},
                )
                await session.execute(delete(FraudCase).where(FraudCase.auction_id == auction_id))
                await session.execute(delete(FraudScore).where(FraudScore.auction_id == auction_id))
                await session.execute(
                    delete(BidProjection).where(
                        BidProjection.auction_id.in_([auction_id, *history_ids])
                    )
                )
                await session.execute(
                    delete(AuctionProjection).where(
                        AuctionProjection.auction_id.in_([auction_id, *history_ids])
                    )
                )
                await session.execute(
                    text('DELETE FROM "ProcessedEvent" WHERE "consumerName" = :queue'),
                    {"queue": queue_name},
                )
            await engine.dispose()

    asyncio.run(scenario())


@pytest.mark.skipif(not DATABASE_URL, reason="set AI_TEST_DATABASE_URL")
def test_post_auction_outbox_failure_rolls_back_real_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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
        event_id = uuid4()
        queue_name = f"queue.ai.events.f17.rollback.{uuid4().hex}"
        history_ids: list[UUID] = []
        start = datetime(2026, 10, 25, 10, 0, tzinfo=UTC)
        ended_at = start + timedelta(hours=1)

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
        register_post_auction_fraud_handlers(registry, settings)
        consumer = RabbitMQConsumer(settings, registry, session_factory)
        event = _ended_event(
            event_id=event_id,
            auction_id=auction_id,
            seller_id=seller_id,
            bidder_id=bidder_id,
            ended_at=ended_at,
        )

        async def fail_enqueue(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("deliberate outbox enqueue failure")

        monkeypatch.setattr("app.fraud.post_auction.enqueue_event", fail_enqueue)

        try:
            async with session_factory() as session, session.begin():
                session.add(
                    AuctionProjection(
                        auction_id=auction_id,
                        product_id=product_id,
                        seller_id=seller_id,
                        status="ACTIVE",
                        start_time=start,
                        end_time=ended_at,
                        starting_price=Decimal("100000"),
                        last_aggregate_version=1,
                        needs_enrichment=False,
                        created_at=start,
                        updated_at=start,
                    )
                )
                for index in range(6):
                    session.add(
                        BidProjection(
                            bid_id=uuid4(),
                            auction_id=auction_id,
                            bidder_id=bidder_id,
                            amount=Decimal(150000 + index * 1000),
                            occurred_at=start + timedelta(minutes=10 + index * 5),
                            aggregate_version=index + 1,
                            created_at=start,
                        )
                    )
                for index in range(10):
                    history_start = start - timedelta(days=index + 2)
                    history_id = uuid4()
                    history_ids.append(history_id)
                    session.add(
                        AuctionProjection(
                            auction_id=history_id,
                            product_id=uuid4(),
                            seller_id=seller_id,
                            status="ENDED",
                            start_time=history_start,
                            end_time=history_start + timedelta(hours=1),
                            starting_price=Decimal("100000"),
                            winner_id=uuid4(),
                            ended_at=history_start + timedelta(hours=1),
                            last_aggregate_version=2,
                            needs_enrichment=False,
                            created_at=history_start,
                            updated_at=history_start + timedelta(hours=1),
                        )
                    )
                    session.add(
                        BidProjection(
                            bid_id=uuid4(),
                            auction_id=history_id,
                            bidder_id=bidder_id,
                            amount=Decimal("150000"),
                            occurred_at=history_start + timedelta(minutes=30),
                            aggregate_version=1,
                            created_at=history_start,
                        )
                    )

            with pytest.raises(RuntimeError, match="deliberate outbox enqueue failure"):
                await consumer._handle_event(event)

            async with session_factory() as session:
                score_count = await session.scalar(
                    select(func.count())
                    .select_from(FraudScore)
                    .where(FraudScore.source_event_id == event_id)
                )
                case_count = await session.scalar(
                    select(func.count())
                    .select_from(FraudCase)
                    .where(FraudCase.auction_id == auction_id)
                )
                outbox_count = await session.scalar(
                    text(
                        'SELECT COUNT(*) FROM "OutboxEvent" '
                        "WHERE envelope->'payload'->>'auctionId' = :auction_id"
                    ),
                    {"auction_id": str(auction_id)},
                )
                processed_count = await session.scalar(
                    text(
                        'SELECT COUNT(*) FROM "ProcessedEvent" '
                        'WHERE "consumerName" = :queue AND "eventId" = :event_id'
                    ),
                    {"queue": queue_name, "event_id": str(event_id)},
                )

            assert score_count == 0
            assert case_count == 0
            assert outbox_count == 0
            assert processed_count == 0
        finally:
            async with session_factory() as session, session.begin():
                await session.execute(
                    text(
                        'DELETE FROM "OutboxEvent" '
                        "WHERE envelope->'payload'->>'auctionId' = :auction_id"
                    ),
                    {"auction_id": str(auction_id)},
                )
                await session.execute(delete(FraudCase).where(FraudCase.auction_id == auction_id))
                await session.execute(delete(FraudScore).where(FraudScore.auction_id == auction_id))
                await session.execute(
                    delete(BidProjection).where(
                        BidProjection.auction_id.in_([auction_id, *history_ids])
                    )
                )
                await session.execute(
                    delete(AuctionProjection).where(
                        AuctionProjection.auction_id.in_([auction_id, *history_ids])
                    )
                )
                await session.execute(
                    text('DELETE FROM "ProcessedEvent" WHERE "consumerName" = :queue'),
                    {"queue": queue_name},
                )
            await engine.dispose()

    asyncio.run(scenario())
