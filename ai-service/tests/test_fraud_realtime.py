from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import joblib
import numpy as np
import pytest
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.fraud.features import (
    FEATURE_NAMES,
    AuctionMetadata,
    BidRecord,
    FeatureSupportCounts,
    FeatureVectorResult,
    HistoricalAuctionRecord,
    extract_runtime_features,
)
from app.fraud.models import FraudScore
from app.fraud.realtime import (
    RULES_MODEL_VERSION,
    RealtimeFraudScorer,
    evaluate_rules,
    load_compatible_artifact,
    register_realtime_fraud_handlers,
    score_features,
)
from app.messaging.envelope import IntegrationEvent
from app.messaging.errors import PermanentMessageError
from app.messaging.registry import EventHandlerRegistry
from app.migrate import upgrade
from app.projections.handlers import register_projection_handlers
from app.projections.models import AuctionProjection, BidProjection


class _SyncBackedAsyncSession:
    """Adapter exposing a migrated SQLite sync Session as an AsyncSession for unit tests."""

    def __init__(self, sync_session: Session) -> None:
        self._sync = sync_session

    @property
    def bind(self) -> Any:
        return self._sync.get_bind()

    def add(self, instance: object) -> None:
        self._sync.add(instance)

    async def get(self, entity: type[Any], ident: Any) -> Any:
        return self._sync.get(entity, ident)

    async def flush(self) -> None:
        self._sync.flush()

    async def execute(self, statement: Any, params: Any = None) -> Any:
        if params is None:
            return self._sync.execute(statement)
        return self._sync.execute(statement, params)


def _feature_result(
    *,
    tendency: float | None = 0.0,
    bidding_ratio: float | None = 0.0,
    winning_ratio: float | None = 0.0,
    history_auctions: int = 0,
    prefix_total_bids: int = 0,
    as_of: datetime | None = None,
) -> FeatureVectorResult:
    resolved_as_of = as_of or datetime(2026, 2, 1, 10, 0, tzinfo=UTC)
    features: dict[str, float | None] = {
        "bidder_tendency": tendency,
        "bidding_ratio": bidding_ratio,
        "successive_outbidding": None,
        "last_bidding": 0.5,
        "auction_bids": 1.0,
        "auction_starting_price": 100000.0,
        "early_bidding": 1.0,
        "winning_ratio": winning_ratio,
        "auction_duration": 3600.0,
    }
    return FeatureVectorResult(
        features=features,
        missing_features=("successive_outbidding",),
        insufficient_data_reasons={},
        support=FeatureSupportCounts(
            bidder_history_auctions=history_auctions,
            bidder_seller_auctions=0,
            bidder_won_auctions=0,
            prefix_total_bids=prefix_total_bids,
            prefix_bidder_bids=0,
            category_peer_auctions=1,
        ),
        stage="realtime",
        as_of=resolved_as_of,
        excluded_future_bids=0,
        excluded_future_history_auctions=0,
    )


def _bid_event(
    *,
    event_id: UUID | None = None,
    auction_id: UUID,
    bidder_id: UUID,
    product_id: UUID | None = None,
    bid_time: datetime | None = None,
    current_price: str = "150000",
    version: int = 2,
) -> IntegrationEvent:
    resolved_time = bid_time or datetime(2026, 2, 1, 10, 15, tzinfo=UTC)
    return IntegrationEvent(
        event_id=str(event_id or uuid4()),
        event_name="bid.placed",
        schema_version=1,
        occurred_at=resolved_time.isoformat(),
        producer="auction",
        aggregate_id=str(auction_id),
        aggregate_version=version,
        correlation_id=str(uuid4()),
        payload={
            "auctionId": str(auction_id),
            "productId": str(product_id or uuid4()),
            "productTitle": "Camera",
            "newBidderId": str(bidder_id),
            "previousBidderId": None,
            "currentPrice": current_price,
            "currency": "VND",
            "bidTime": resolved_time.isoformat(),
        },
        demo=None,
    )


def _make_lightweight_pipeline() -> Pipeline:
    rng = np.random.default_rng(42)
    x_train = rng.normal(loc=0.0, scale=1.0, size=(20, len(FEATURE_NAMES)))
    y_train = np.array([0] * 10 + [1] * 10, dtype=np.int64)
    x_train[10:] += 2.5
    pipeline = Pipeline(
        steps=[
            ("imputer", SimpleImputer(strategy="median")),
            ("model", LogisticRegression(random_state=42)),
        ]
    )
    pipeline.fit(x_train, y_train)
    return pipeline


def test_rule_evaluation_respects_support_thresholds_and_boundaries() -> None:
    insufficient = _feature_result(
        tendency=1.0,
        bidding_ratio=1.0,
        winning_ratio=0.0,
        history_auctions=4,
        prefix_total_bids=5,
    )
    eval_insufficient = evaluate_rules(insufficient)
    assert eval_insufficient.score == 0.0
    assert eval_insufficient.flagged is False
    assert eval_insufficient.reasons == ()

    one_signal = _feature_result(
        tendency=0.80,
        bidding_ratio=0.80,
        winning_ratio=0.0,
        history_auctions=5,
        prefix_total_bids=5,
    )
    eval_one = evaluate_rules(one_signal)
    assert eval_one.score == round(1 / 3, 6)
    assert eval_one.flagged is False
    assert eval_one.reasons == ("high_seller_concentration",)

    two_signals = _feature_result(
        tendency=0.80,
        bidding_ratio=0.50,
        winning_ratio=0.0,
        history_auctions=9,
        prefix_total_bids=6,
    )
    eval_two = evaluate_rules(two_signals)
    assert eval_two.score == round(2 / 3, 6)
    assert eval_two.flagged is True
    assert eval_two.reasons == ("high_seller_concentration", "high_bidding_ratio")

    three_signals = _feature_result(
        tendency=0.90,
        bidding_ratio=0.75,
        winning_ratio=0.10,
        history_auctions=10,
        prefix_total_bids=6,
    )
    eval_three = evaluate_rules(three_signals)
    assert eval_three.score == 1.0
    assert eval_three.flagged is True
    assert eval_three.reasons == (
        "high_seller_concentration",
        "high_bidding_ratio",
        "low_winning_ratio",
    )

    missing_values = _feature_result(
        tendency=None,
        bidding_ratio=None,
        winning_ratio=None,
        history_auctions=20,
        prefix_total_bids=20,
    )
    eval_missing = evaluate_rules(missing_values)
    assert eval_missing.score == 0.0
    assert eval_missing.flagged is False
    assert eval_missing.reasons == ()


def test_config_treats_empty_model_paths_as_none(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    key_path = tmp_path / "public.pem"
    key_path.write_text("public", encoding="utf-8")
    monkeypatch.setenv("AI_DATABASE_URL", "postgresql+psycopg://ai_app:pw@localhost:5432/ai_db")
    monkeypatch.setenv("JWT_PUBLIC_KEY_PATH", str(key_path))
    monkeypatch.setenv("JWT_ISSUER", "online-auction")
    monkeypatch.setenv("JWT_AUDIENCE", "online-auction-api")
    monkeypatch.setenv("AI_FRAUD_MODEL_PATH", "   ")
    monkeypatch.setenv("AI_FRAUD_MODEL_CARD_PATH", "")

    loaded = Settings(_env_file=None)  # type: ignore[call-arg]
    assert loaded.ai_fraud_model_path is None
    assert loaded.ai_fraud_model_card_path is None


def test_artifact_loader_rejects_missing_incompatible_and_invalid_artifacts(
    tmp_path: Path,
) -> None:
    assert load_compatible_artifact(None) is None
    assert load_compatible_artifact(tmp_path / "missing.joblib") is None

    model_path = tmp_path / "model.joblib"
    joblib.dump(_make_lightweight_pipeline(), model_path)
    assert load_compatible_artifact(model_path) is None

    card_path = tmp_path / "model_card.json"

    def write_card(payload: dict[str, Any]) -> None:
        card_path.write_text(json.dumps(payload), encoding="utf-8")

    # Reject UCI-incompatible E1 style metadata.
    write_card(
        {
            "modelVersion": "e1-lr-uci-v1",
            "featureNames": list(FEATURE_NAMES),
            "threshold": 0.5,
            "runtimeCompatibility": {"compatible_for_direct_runtime_inference": False},
        }
    )
    assert load_compatible_artifact(model_path, card_path) is None

    # Reject forbidden ID columns in featureNames.
    write_card(
        {
            "modelVersion": "bad-features-v1",
            "featureNames": [*FEATURE_NAMES[:8], "Auction_ID"],
            "threshold": 0.5,
            "runtimeCompatibility": {"compatibleForRuntime": True},
        }
    )
    assert load_compatible_artifact(model_path, card_path) is None

    # Reject invalid threshold outside (0, 1).
    write_card(
        {
            "modelVersion": "bad-threshold-v1",
            "featureNames": list(FEATURE_NAMES),
            "threshold": 1.0,
            "runtimeCompatibility": {"compatibleForRuntime": True},
        }
    )
    assert load_compatible_artifact(model_path, card_path) is None

    # Reject unsupported stage.
    write_card(
        {
            "modelVersion": "post-only-v1",
            "featureNames": list(FEATURE_NAMES),
            "threshold": 0.5,
            "supportedStages": ["post_auction"],
            "runtimeCompatibility": {"compatibleForRuntime": True},
        }
    )
    assert load_compatible_artifact(model_path, card_path) is None

    # Reject corrupted joblib binary even with valid card.
    write_card(
        {
            "modelVersion": "light-lr-runtime-v1",
            "featureNames": list(FEATURE_NAMES),
            "threshold": 0.6,
            "handlesMissingValues": True,
            "runtimeCompatibility": {"compatibleForRuntime": True},
        }
    )
    corrupt_path = tmp_path / "corrupt.joblib"
    corrupt_path.write_bytes(b"not-a-joblib-file")
    assert load_compatible_artifact(corrupt_path, card_path) is None


def test_compatible_model_artifact_scores_and_falls_back_on_inference_error(
    tmp_path: Path,
) -> None:
    model_path = tmp_path / "runtime_lr.joblib"
    card_path = tmp_path / "runtime_lr_card.json"
    joblib.dump(_make_lightweight_pipeline(), model_path)
    card_path.write_text(
        json.dumps(
            {
                "modelVersion": "light-lr-runtime-v1",
                "featureNames": list(FEATURE_NAMES),
                "threshold": 0.5,
                "handlesMissingValues": True,
                "supportedStages": ["realtime", "post_auction"],
                "runtimeCompatibility": {"compatibleForRuntime": True},
            }
        ),
        encoding="utf-8",
    )

    artifact = load_compatible_artifact(model_path, card_path)
    assert artifact is not None
    assert artifact.model_version == "light-lr-runtime-v1"

    decision = score_features(
        _feature_result(
            tendency=0.9,
            bidding_ratio=0.8,
            winning_ratio=0.0,
            history_auctions=10,
            prefix_total_bids=8,
        ),
        artifact,
    )
    assert decision.mode == "model"
    assert decision.model_version == "light-lr-runtime-v1"
    assert 0.0 <= decision.score <= 1.0
    assert len(decision.reasons) <= 3

    # Failing estimator triggers clean fallback to rules-v1.
    class FailingEstimator:
        def predict_proba(self, _x: Any) -> Any:
            raise RuntimeError("inference boom")

    broken_artifact = artifact.__class__(
        model_version="broken-v1",
        feature_names=artifact.feature_names,
        threshold=artifact.threshold,
        handles_missing_values=True,
        estimator=FailingEstimator(),
    )
    fallback_decision = score_features(
        _feature_result(
            tendency=0.9,
            bidding_ratio=0.8,
            winning_ratio=0.0,
            history_auctions=10,
            prefix_total_bids=8,
        ),
        broken_artifact,
    )
    assert fallback_decision.mode == "rules"
    assert fallback_decision.model_version == RULES_MODEL_VERSION
    assert fallback_decision.flagged is True


def test_realtime_handler_persists_fraud_score_dedupes_and_excludes_future_data(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "f15_unit.sqlite"
    db_url = f"sqlite:///{db_path.as_posix()}"
    upgrade(db_url)
    engine = create_engine(db_url)
    session_factory = sessionmaker(engine, expire_on_commit=False)

    seller_id = uuid4()
    category_id = uuid4()
    bidder_id = uuid4()
    other_bidder_id = uuid4()
    current_auction_id = uuid4()
    product_id = uuid4()
    base_start = datetime(2026, 2, 1, 10, 0, tzinfo=UTC)
    base_end = datetime(2026, 2, 1, 12, 0, tzinfo=UTC)

    try:
        with session_factory() as sync_session:
            with sync_session.begin():
                # 5 ended historical auctions with the same seller before start_time -> tendency=1.0
                for idx in range(5):
                    hist_id = uuid4()
                    hist_start = base_start - timedelta(days=10 - idx)
                    hist_end = hist_start + timedelta(hours=1)
                    sync_session.add(
                        AuctionProjection(
                            auction_id=hist_id,
                            product_id=uuid4(),
                            seller_id=seller_id,
                            category_id=category_id,
                            status="ENDED",
                            start_time=hist_start,
                            end_time=hist_end,
                            starting_price=Decimal("100000.00"),
                            winner_id=other_bidder_id,
                            ended_at=hist_end,
                            last_aggregate_version=3,
                            needs_enrichment=False,
                            created_at=hist_start,
                            updated_at=hist_end,
                        )
                    )
                    sync_session.add(
                        BidProjection(
                            bid_id=uuid4(),
                            auction_id=hist_id,
                            bidder_id=bidder_id,
                            amount=Decimal("110000.00"),
                            occurred_at=hist_start + timedelta(minutes=15),
                            aggregate_version=2,
                            created_at=hist_start,
                        )
                    )

                # Future ended auction ending AFTER current startTime -> MUST be excluded.
                future_hist_id = uuid4()
                sync_session.add(
                    AuctionProjection(
                        auction_id=future_hist_id,
                        product_id=uuid4(),
                        seller_id=uuid4(),
                        category_id=category_id,
                        status="ENDED",
                        start_time=base_start - timedelta(minutes=30),
                        end_time=base_start + timedelta(minutes=30),
                        starting_price=Decimal("100000.00"),
                        winner_id=bidder_id,
                        ended_at=base_start,
                        last_aggregate_version=2,
                        needs_enrichment=False,
                        created_at=base_start,
                        updated_at=base_start,
                    )
                )
                sync_session.add(
                    BidProjection(
                        bid_id=uuid4(),
                        auction_id=future_hist_id,
                        bidder_id=bidder_id,
                        amount=Decimal("120000.00"),
                        occurred_at=base_start - timedelta(minutes=10),
                        aggregate_version=1,
                        created_at=base_start,
                    )
                )

                # Current active auction + 5 earlier bids + 1 future bid after target bidTime.
                sync_session.add(
                    AuctionProjection(
                        auction_id=current_auction_id,
                        product_id=product_id,
                        seller_id=seller_id,
                        category_id=category_id,
                        status="ACTIVE",
                        start_time=base_start,
                        end_time=base_end,
                        starting_price=Decimal("100000.00"),
                        current_price=Decimal("150000.00"),
                        bid_increment=Decimal("10000.00"),
                        currency="VND",
                        last_aggregate_version=1,
                        needs_enrichment=False,
                        created_at=base_start,
                        updated_at=base_start,
                    )
                )
                for idx in range(5):
                    sync_session.add(
                        BidProjection(
                            bid_id=uuid4(),
                            auction_id=current_auction_id,
                            bidder_id=bidder_id if idx < 3 else other_bidder_id,
                            amount=Decimal(str(110000 + idx * 10000)),
                            occurred_at=base_start + timedelta(minutes=5 + idx),
                            aggregate_version=2 + idx,
                            created_at=base_start,
                        )
                    )
                # Future bid inside same auction AFTER target bidTime -> MUST be excluded.
                sync_session.add(
                    BidProjection(
                        bid_id=uuid4(),
                        auction_id=current_auction_id,
                        bidder_id=other_bidder_id,
                        amount=Decimal("999000.00"),
                        occurred_at=base_start + timedelta(minutes=40),
                        aggregate_version=99,
                        created_at=base_start,
                    )
                )

            target_bid_time = base_start + timedelta(minutes=20)
            target_event_id = uuid4()
            bid_ev = _bid_event(
                event_id=target_event_id,
                auction_id=current_auction_id,
                bidder_id=bidder_id,
                product_id=product_id,
                bid_time=target_bid_time,
                current_price="160000",
                version=7,
            )

            registry = EventHandlerRegistry()
            register_projection_handlers(registry)
            register_realtime_fraud_handlers(registry)

            with sync_session.begin():
                async_adapter = cast(AsyncSession, _SyncBackedAsyncSession(sync_session))
                asyncio.run(registry.dispatch(async_adapter, bid_ev))
                # Replay same event directly to handler -> ON CONFLICT DO NOTHING dedupes.
                asyncio.run(registry.dispatch(async_adapter, bid_ev))

            rows = (
                sync_session.execute(
                    select(FraudScore).where(FraudScore.source_event_id == target_event_id)
                )
                .scalars()
                .all()
            )
            assert len(rows) == 1
            saved = rows[0]
            assert saved.auction_id == current_auction_id
            assert saved.bidder_id == bidder_id
            assert saved.stage == "realtime"
            assert saved.model_version == RULES_MODEL_VERSION
            assert saved.flagged is True
            assert saved.score == round(2 / 3, 6)
            assert saved.reasons == ["high_seller_concentration", "high_bidding_ratio"]
            assert set(saved.features.keys()) == set(FEATURE_NAMES)
            assert saved.features["auction_starting_price"] == 100000.0
            assert saved.features["successive_outbidding"] is None
            assert saved.features["bidder_tendency"] == 1.0
            # 4 bidder bids out of 6 prefix bids (future bid at +40m excluded).
            assert saved.features["bidding_ratio"] == pytest.approx(4 / 6)
            sync_session.rollback()

            # Check DB constraints reject invalid score / stage.
            with pytest.raises(IntegrityError):
                with sync_session.begin():
                    sync_session.add(
                        FraudScore(
                            id=uuid4(),
                            source_event_id=uuid4(),
                            auction_id=current_auction_id,
                            bidder_id=bidder_id,
                            stage="realtime",
                            score=1.5,
                            flagged=False,
                            reasons=[],
                            features={},
                            model_version=RULES_MODEL_VERSION,
                            scored_at=target_bid_time,
                            created_at=target_bid_time,
                        )
                    )
            with pytest.raises(IntegrityError):
                with sync_session.begin():
                    sync_session.add(
                        FraudScore(
                            id=uuid4(),
                            source_event_id=uuid4(),
                            auction_id=current_auction_id,
                            bidder_id=bidder_id,
                            stage="invalid",
                            score=0.5,
                            flagged=False,
                            reasons=[],
                            features={},
                            model_version=RULES_MODEL_VERSION,
                            scored_at=target_bid_time,
                            created_at=target_bid_time,
                        )
                    )
    finally:
        engine.dispose()


def test_out_of_order_bid_is_still_scored_and_invalid_aggregate_rejected(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "f15_out_of_order.sqlite"
    db_url = f"sqlite:///{db_path.as_posix()}"
    upgrade(db_url)
    engine = create_engine(db_url)
    session_factory = sessionmaker(engine, expire_on_commit=False)

    auction_id = uuid4()
    bidder_id = uuid4()
    scorer = RealtimeFraudScorer()

    try:
        with session_factory() as sync_session:
            with sync_session.begin():
                sync_session.add(
                    AuctionProjection(
                        auction_id=auction_id,
                        product_id=uuid4(),
                        seller_id=uuid4(),
                        status="ENDED",
                        start_time=datetime(2026, 2, 1, 10, 0, tzinfo=UTC),
                        end_time=datetime(2026, 2, 1, 11, 0, tzinfo=UTC),
                        starting_price=Decimal("100000.00"),
                        last_aggregate_version=10,
                        needs_enrichment=False,
                        created_at=datetime(2026, 2, 1, 10, 0, tzinfo=UTC),
                        updated_at=datetime(2026, 2, 1, 11, 0, tzinfo=UTC),
                    )
                )

            late_bid = _bid_event(
                auction_id=auction_id,
                bidder_id=bidder_id,
                bid_time=datetime(2026, 2, 1, 10, 30, tzinfo=UTC),
                version=3,
            )
            registry = EventHandlerRegistry()
            register_projection_handlers(registry)
            registry.register("bid.placed", scorer.handle_bid_placed)

            with sync_session.begin():
                async_adapter = cast(AsyncSession, _SyncBackedAsyncSession(sync_session))
                asyncio.run(registry.dispatch(async_adapter, late_bid))

            saved = sync_session.execute(
                select(FraudScore).where(FraudScore.source_event_id == UUID(late_bid.event_id))
            ).scalar_one()
            assert saved.features["last_bidding"] == pytest.approx(0.5)
            assert saved.features["auction_starting_price"] == 100000.0

            mismatched = IntegrationEvent(
                event_id=str(uuid4()),
                event_name="bid.placed",
                schema_version=1,
                occurred_at="2026-02-01T10:30:00Z",
                producer="auction",
                aggregate_id=str(uuid4()),
                aggregate_version=1,
                correlation_id=str(uuid4()),
                payload=late_bid.payload,
                demo=None,
            )
            with pytest.raises(PermanentMessageError, match="AGGREGATE_ID_MISMATCH"):
                asyncio.run(
                    scorer.handle_bid_placed(
                        cast(AsyncSession, _SyncBackedAsyncSession(sync_session)),
                        mismatched,
                    )
                )
    finally:
        engine.dispose()


def test_realtime_event_dedupe_partial_index_blocks_second_bidder_for_same_event(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "f15_partial_uq.sqlite"
    db_url = f"sqlite:///{db_path.as_posix()}"
    upgrade(db_url)
    engine = create_engine(db_url)
    try:
        shared_event_id = uuid4()
        auction_id = uuid4()
        now = datetime(2026, 2, 1, 10, 0, tzinfo=UTC)
        with engine.begin() as conn:
            conn.execute(
                text(
                    'INSERT INTO "FraudScore" '
                    '("id","sourceEventId","auctionId","bidderId","stage","score",'
                    '"flagged","reasons","features","modelVersion","scoredAt","createdAt") '
                    "VALUES (:id,:ev,:auc,:bid1,'realtime',0.0,0,'[]','{}','rules-v1',:t,:t)"
                ),
                {
                    "id": str(uuid4()),
                    "ev": str(shared_event_id),
                    "auc": str(auction_id),
                    "bid1": str(uuid4()),
                    "t": now,
                },
            )
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        'INSERT INTO "FraudScore" '
                        '("id","sourceEventId","auctionId","bidderId","stage","score",'
                        '"flagged","reasons","features","modelVersion","scoredAt","createdAt") '
                        "VALUES (:id,:ev,:auc,:bid2,'realtime',0.0,0,'[]','{}','rules-v1',:t,:t)"
                    ),
                    {
                        "id": str(uuid4()),
                        "ev": str(shared_event_id),
                        "auc": str(auction_id),
                        "bid2": str(uuid4()),
                        "t": now,
                    },
                )
    finally:
        engine.dispose()


def test_extract_runtime_features_parity_check_matches_expected_types() -> None:
    start = datetime(2026, 2, 1, 10, 0, tzinfo=UTC)
    end = datetime(2026, 2, 1, 11, 0, tzinfo=UTC)
    res = extract_runtime_features(
        auction=AuctionMetadata(
            auction_id="a1",
            seller_id="s1",
            category_id=None,
            starting_price_vnd="100000",
            start_time=start,
            end_time=end,
        ),
        bidder_id="b1",
        stage="realtime",
        as_of=start + timedelta(minutes=30),
        bids=[BidRecord(event_id="e1", bidder_id="b1", bid_time=start + timedelta(minutes=30))],
        bidder_history=[
            HistoricalAuctionRecord(
                auction_id="h1",
                seller_id="s1",
                category_id=None,
                start_time=start - timedelta(days=2),
                ended_at=start - timedelta(days=1),
                winner_id="b2",
            )
        ],
    )
    assert res.features["auction_starting_price"] == 100000.0
    assert res.features["auction_duration"] == 3600.0
