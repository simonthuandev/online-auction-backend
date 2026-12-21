from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import numpy as np
import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, sessionmaker

from app.fraud.features import (
    FEATURE_NAMES,
    FeatureSupportCounts,
    FeatureVectorResult,
)
from app.fraud.models import FraudCase, FraudScore
from app.fraud.post_auction import (
    PostAuctionFraudScorer,
    explain_model_reasons,
)
from app.fraud.realtime import (
    DEFAULT_RULE_CONFIG,
    LoadedModelArtifact,
)
from app.messaging.envelope import IntegrationEvent
from app.messaging.registry import EventHandlerRegistry
from app.migrate import upgrade
from app.projections.handlers import register_projection_handlers
from app.projections.models import AuctionProjection, BidProjection


class _SyncBackedAsyncSession:
    def __init__(self, sync_session: Session) -> None:
        self._sync = sync_session

    @property
    def bind(self) -> Any:
        return self._sync.get_bind()

    def get_bind(self) -> Any:
        return self._sync.get_bind()

    async def get(self, entity: type[Any], ident: Any) -> Any:
        return self._sync.get(entity, ident)

    async def execute(self, statement: Any, params: Any = None) -> Any:
        if params is None:
            return self._sync.execute(statement)
        return self._sync.execute(statement, params)

    async def flush(self) -> None:
        self._sync.flush()


def _feature_result() -> FeatureVectorResult:
    return FeatureVectorResult(
        features={
            "bidder_tendency": 1.0,
            "bidding_ratio": 1.0,
            "successive_outbidding": None,
            "last_bidding": 1.0,
            "auction_bids": None,
            "auction_starting_price": 100000.0,
            "early_bidding": 1.0,
            "winning_ratio": 0.0,
            "auction_duration": 3600.0,
        },
        missing_features=("successive_outbidding", "auction_bids"),
        insufficient_data_reasons={},
        support=FeatureSupportCounts(
            bidder_history_auctions=10,
            bidder_seller_auctions=10,
            bidder_won_auctions=0,
            prefix_total_bids=6,
            prefix_bidder_bids=6,
            category_peer_auctions=0,
        ),
        stage="post_auction",
        as_of=datetime(2026, 2, 1, 11, 0, tzinfo=UTC),
        excluded_future_bids=0,
        excluded_future_history_auctions=0,
    )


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
            "productTitle": "Post-auction fraud test",
            "productThumbnail": None,
            "sellerId": str(seller_id),
            "winnerId": str(bidder_id),
            "finalPrice": "160000",
            "currency": "VND",
            "endedAt": ended_at.isoformat().replace("+00:00", "Z"),
        },
        demo=None,
    )


def _add_auction_and_bids(
    sync_session: Session,
    *,
    auction_id: UUID,
    seller_id: UUID,
    bidder_id: UUID,
    start: datetime,
    ended_at: datetime,
) -> None:
    sync_session.add(
        AuctionProjection(
            auction_id=auction_id,
            product_id=uuid4(),
            seller_id=seller_id,
            status="ACTIVE",
            start_time=start,
            end_time=start + timedelta(hours=1),
            starting_price=Decimal("100000.00"),
            last_aggregate_version=1,
            needs_enrichment=False,
            created_at=start,
            updated_at=start,
        )
    )
    for index in range(6):
        sync_session.add(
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


def _add_history(
    sync_session: Session,
    *,
    seller_id: UUID,
    bidder_id: UUID,
    current_start: datetime,
) -> None:
    for index in range(10):
        history_id = uuid4()
        history_start = current_start - timedelta(days=index + 2)
        sync_session.add(
            AuctionProjection(
                auction_id=history_id,
                product_id=uuid4(),
                seller_id=seller_id,
                status="ENDED",
                start_time=history_start,
                end_time=history_start + timedelta(hours=1),
                starting_price=Decimal("100000.00"),
                winner_id=uuid4(),
                ended_at=history_start + timedelta(hours=1),
                last_aggregate_version=2,
                needs_enrichment=False,
                created_at=history_start,
                updated_at=history_start + timedelta(hours=1),
            )
        )
        sync_session.add(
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


def test_shap_reasons_are_positive_sorted_and_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeExplainer:
        def __init__(self, _estimator: object) -> None:
            pass

        def shap_values(self, _vector: Any) -> np.ndarray[Any, Any]:
            values = np.zeros((1, len(FEATURE_NAMES)))
            values[0, 0] = 0.9
            values[0, 1] = 0.8
            values[0, 2] = 0.7
            values[0, 3] = 0.6
            values[0, 4] = -0.2
            return values

    monkeypatch.setattr("app.fraud.post_auction.shap.TreeExplainer", FakeExplainer)
    artifact = LoadedModelArtifact(
        model_version="test-model",
        feature_names=FEATURE_NAMES,
        threshold=0.5,
        handles_missing_values=True,
        estimator=object(),
        shap_compatible=True,
    )

    assert explain_model_reasons(artifact, _feature_result()) == (
        "high_seller_concentration",
        "high_bidding_ratio",
        "successive_outbidding",
    )


def test_shap_failure_falls_back_to_rule_reasons(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_shap(*_args: Any, **_kwargs: Any) -> tuple[str, ...]:
        raise RuntimeError("SHAP unavailable")

    monkeypatch.setattr("app.fraud.post_auction.explain_model_reasons", fail_shap)
    artifact = LoadedModelArtifact(
        model_version="test-model",
        feature_names=FEATURE_NAMES,
        threshold=0.5,
        handles_missing_values=True,
        estimator=object(),
        shap_compatible=True,
    )
    scorer = PostAuctionFraudScorer(artifact=artifact)
    reasons = asyncio.run(
        scorer._reasons_for_decision(
            _feature_result(),
            "model",
            True,
            True,
            ("high_seller_concentration",),
        )
    )
    assert reasons == ("high_seller_concentration",)


def test_post_auction_handler_is_atomic_and_replay_is_idempotent(tmp_path: Path) -> None:
    database_url = f"sqlite:///{(tmp_path / 'post_auction.sqlite').as_posix()}"
    upgrade(database_url)
    engine = create_engine(database_url)
    session_factory = sessionmaker(engine, expire_on_commit=False)
    seller_id = uuid4()
    bidder_id = uuid4()
    below_threshold_bidder_id = uuid4()
    auction_id = uuid4()
    event_id = uuid4()
    start = datetime(2026, 2, 1, 10, 0, tzinfo=UTC)
    ended_at = start + timedelta(hours=1)
    schema_dir = Path(__file__).resolve().parents[2] / "contracts" / "events"

    try:
        with session_factory() as sync_session:
            with sync_session.begin():
                _add_history(
                    sync_session,
                    seller_id=seller_id,
                    bidder_id=bidder_id,
                    current_start=start,
                )
                _add_auction_and_bids(
                    sync_session,
                    auction_id=auction_id,
                    seller_id=seller_id,
                    bidder_id=bidder_id,
                    start=start,
                    ended_at=ended_at,
                )
                sync_session.add(
                    BidProjection(
                        bid_id=uuid4(),
                        auction_id=auction_id,
                        bidder_id=below_threshold_bidder_id,
                        amount=Decimal("155000"),
                        occurred_at=start + timedelta(minutes=45),
                        aggregate_version=7,
                        created_at=start,
                    )
                )

            registry = EventHandlerRegistry()
            register_projection_handlers(registry)
            scorer = PostAuctionFraudScorer(
                rule_config=DEFAULT_RULE_CONFIG,
                schema_dir=schema_dir,
            )
            registry.register("auction.ended", scorer.handle_auction_ended)
            event = _ended_event(
                event_id=event_id,
                auction_id=auction_id,
                seller_id=seller_id,
                bidder_id=bidder_id,
                ended_at=ended_at,
            )

            with sync_session.begin():
                adapter = cast(AsyncSession, _SyncBackedAsyncSession(sync_session))
                asyncio.run(registry.dispatch(adapter, event))
                asyncio.run(registry.dispatch(adapter, event))

            score = sync_session.execute(
                select(FraudScore).where(
                    FraudScore.source_event_id == event_id,
                    FraudScore.bidder_id == bidder_id,
                )
            ).scalar_one()
            below_threshold_score = sync_session.execute(
                select(FraudScore).where(
                    FraudScore.source_event_id == event_id,
                    FraudScore.bidder_id == below_threshold_bidder_id,
                )
            ).scalar_one()
            case = sync_session.execute(
                select(FraudCase).where(
                    FraudCase.auction_id == auction_id,
                    FraudCase.bidder_id == bidder_id,
                )
            ).scalar_one()
            assert score.stage == "post_auction"
            assert score.threshold == pytest.approx(2 / 3)
            assert score.mode == "rules"
            assert score.features["successive_outbidding"] is None
            assert below_threshold_score.flagged is False
            assert below_threshold_score.score == 0.0
            assert case.status == "PENDING"
            assert case.fraud_score_id == score.id
            assert case.reasons == [
                "high_seller_concentration",
                "high_bidding_ratio",
                "low_winning_ratio",
            ]
            assert (
                sync_session.execute(text('SELECT COUNT(*) FROM "OutboxEvent"')).scalar_one() == 1
            )
            assert sync_session.execute(text('SELECT COUNT(*) FROM "FraudScore"')).scalar_one() == 2
            envelope = json.loads(
                str(sync_session.execute(text('SELECT envelope FROM "OutboxEvent"')).scalar_one())
            )
            assert envelope["payload"]["caseId"] == str(case.id)
            assert envelope["aggregateVersion"] == 1
    finally:
        engine.dispose()


def test_post_auction_enqueue_failure_rolls_back_score_and_case(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_url = f"sqlite:///{(tmp_path / 'post_auction_rollback.sqlite').as_posix()}"
    upgrade(database_url)
    engine = create_engine(database_url)
    session_factory = sessionmaker(engine, expire_on_commit=False)
    seller_id = uuid4()
    bidder_id = uuid4()
    auction_id = uuid4()
    event_id = uuid4()
    start = datetime(2026, 2, 2, 10, 0, tzinfo=UTC)
    ended_at = start + timedelta(hours=1)
    schema_dir = Path(__file__).resolve().parents[2] / "contracts" / "events"

    async def fail_enqueue(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("enqueue failed")

    monkeypatch.setattr("app.fraud.post_auction.enqueue_event", fail_enqueue)

    try:
        with session_factory() as sync_session:
            with sync_session.begin():
                _add_history(
                    sync_session,
                    seller_id=seller_id,
                    bidder_id=bidder_id,
                    current_start=start,
                )
                _add_auction_and_bids(
                    sync_session,
                    auction_id=auction_id,
                    seller_id=seller_id,
                    bidder_id=bidder_id,
                    start=start,
                    ended_at=ended_at,
                )

            registry = EventHandlerRegistry()
            register_projection_handlers(registry)
            scorer = PostAuctionFraudScorer(
                rule_config=DEFAULT_RULE_CONFIG,
                schema_dir=schema_dir,
            )
            registry.register("auction.ended", scorer.handle_auction_ended)
            event = _ended_event(
                event_id=event_id,
                auction_id=auction_id,
                seller_id=seller_id,
                bidder_id=bidder_id,
                ended_at=ended_at,
            )

            with pytest.raises(RuntimeError, match="enqueue failed"):
                with sync_session.begin():
                    adapter = cast(AsyncSession, _SyncBackedAsyncSession(sync_session))
                    asyncio.run(registry.dispatch(adapter, event))

            assert (
                sync_session.execute(
                    select(FraudScore).where(FraudScore.source_event_id == event_id)
                )
                .scalars()
                .all()
                == []
            )
            assert (
                sync_session.execute(select(FraudCase).where(FraudCase.auction_id == auction_id))
                .scalars()
                .all()
                == []
            )
            assert (
                sync_session.execute(text('SELECT COUNT(*) FROM "OutboxEvent"')).scalar_one() == 0
            )
    finally:
        engine.dispose()
