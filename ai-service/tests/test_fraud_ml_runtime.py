from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.fraud.features import (
    ML_FEATURE_NAMES,
    ML_FEATURE_SCHEMA,
    ML_SCHEMA_VERSION,
    AuctionMetadata,
    BidRecord,
    extract_ml_runtime_features,
    extract_runtime_features,
)
from app.fraud.models import FraudCase, FraudScore
from app.fraud.post_auction import PostAuctionFraudScorer
from app.fraud.realtime import (
    RULES_MODEL_VERSION,
    LoadedModelArtifact,
    load_compatible_artifact_with_reason,
    score_features,
)
from app.fraud.verify_runtime_model import run_feature_alignment_checks
from app.main import create_app
from app.messaging.envelope import IntegrationEvent
from app.migrate import upgrade
from app.projections.models import AuctionProjection, BidProjection
from tests.test_fraud_post_auction import _SyncBackedAsyncSession

MODEL_PATH = (
    Path(__file__).resolve().parents[1]
    / "models"
    / "random_forest-runtime-v2-45de826-s42.joblib"
)
CARD_PATH = (
    Path(__file__).resolve().parents[1]
    / "models"
    / "random_forest-runtime-v2-45de826-s42.model_card.json"
)


def test_feature_alignment_five_hand_calculated_cases() -> None:
    cases = run_feature_alignment_checks()
    assert len(cases) >= 5
    for _, vec in cases:
        assert len(vec) == len(ML_FEATURE_NAMES)
        assert all(np.isfinite(v) for v in vec)


def test_fallback_on_missing_schema_mismatch_corrupt_and_inference_error(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 1. Missing model file
    missing_art, reason = load_compatible_artifact_with_reason(tmp_path / "nope.joblib")
    assert missing_art is None
    assert reason == "missing_model_file"

    # 2. Schema mismatch (wrong feature order / unit)
    model_copy = tmp_path / "rf.joblib"
    model_copy.write_bytes(MODEL_PATH.read_bytes())
    bad_card = tmp_path / "bad_card.json"
    card_data = json.loads(CARD_PATH.read_text(encoding="utf-8"))
    bad_schema = json.loads(json.dumps(ML_FEATURE_SCHEMA))
    bad_schema["features"][0]["unit"] = "wrong_unit"
    card_data["feature_schema"] = bad_schema
    bad_card.write_text(json.dumps(card_data), encoding="utf-8")

    mismatch_art, reason = load_compatible_artifact_with_reason(model_copy, bad_card)
    assert mismatch_art is None
    assert reason == "feature_schema_mismatch"

    # 3. Corrupt joblib file
    corrupt_model = tmp_path / "corrupt.joblib"
    corrupt_model.write_bytes(b"corrupted-bytes")
    good_card = tmp_path / "good_card.json"
    good_card.write_bytes(CARD_PATH.read_bytes())
    corrupt_art, reason = load_compatible_artifact_with_reason(corrupt_model, good_card)
    assert corrupt_art is None
    assert reason is not None

    # 4. Runtime inference exception -> falls back cleanly to rules-v1
    class BoomEstimator:
        def predict_proba(self, _x: Any) -> Any:
            raise RuntimeError("boom")

    boom_art = LoadedModelArtifact(
        model_version="boom-v2",
        feature_names=ML_FEATURE_NAMES,
        threshold=0.5,
        handles_missing_values=False,
        estimator=BoomEstimator(),
        shap_compatible=False,
        schema_version=ML_SCHEMA_VERSION,
    )
    t0 = datetime(2026, 3, 1, 10, 0, tzinfo=UTC)
    auc = AuctionMetadata("a1", "s1", "c1", "500000", t0, t0 + timedelta(hours=4))
    bids = [BidRecord("e1", "b1", t0 + timedelta(hours=1))]
    rules_res = extract_runtime_features(
        auction=auc,
        bidder_id="b1",
        stage="post_auction",
        as_of=t0 + timedelta(hours=4),
        bids=bids,
        bidder_history=[],
    )
    ml_res = extract_ml_runtime_features(
        auction=auc,
        bidder_id="b1",
        stage="post_auction",
        as_of=t0 + timedelta(hours=4),
        bids=bids,
        bidder_history=[],
    )
    decision = score_features(rules_res, boom_art, ml_feature_result=ml_res)
    assert decision.mode == "rules"
    assert decision.model_version == RULES_MODEL_VERSION


def test_threshold_boundary_below_and_above() -> None:
    class FixedProbEstimator:
        def __init__(self, prob: float) -> None:
            self._prob = prob

        def predict_proba(self, _x: Any) -> np.ndarray:
            return np.asarray([[1.0 - self._prob, self._prob]], dtype=np.float64)

    t0 = datetime(2026, 3, 1, 10, 0, tzinfo=UTC)
    auc = AuctionMetadata("a1", "s1", "c1", "500000", t0, t0 + timedelta(hours=4))
    bids = [BidRecord("e1", "b1", t0 + timedelta(hours=1))]
    rules_res = extract_runtime_features(
        auction=auc,
        bidder_id="b1",
        stage="post_auction",
        as_of=t0 + timedelta(hours=4),
        bids=bids,
        bidder_history=[],
    )
    ml_res = extract_ml_runtime_features(
        auction=auc,
        bidder_id="b1",
        stage="post_auction",
        as_of=t0 + timedelta(hours=4),
        bids=bids,
        bidder_history=[],
    )

    threshold = 0.550936
    below_art = LoadedModelArtifact(
        model_version="boundary-v2",
        feature_names=ML_FEATURE_NAMES,
        threshold=threshold,
        handles_missing_values=False,
        estimator=FixedProbEstimator(threshold - 0.0001),
        schema_version=ML_SCHEMA_VERSION,
    )
    above_art = LoadedModelArtifact(
        model_version="boundary-v2",
        feature_names=ML_FEATURE_NAMES,
        threshold=threshold,
        handles_missing_values=False,
        estimator=FixedProbEstimator(threshold + 0.0001),
        schema_version=ML_SCHEMA_VERSION,
    )

    d_below = score_features(rules_res, below_art, ml_feature_result=ml_res)
    d_above = score_features(rules_res, above_art, ml_feature_result=ml_res)
    assert d_below.flagged is False
    assert d_above.flagged is True
    assert d_above.model_version == "boundary-v2"


def test_e2e_auction_ended_idempotent_with_runtime_ml_model(tmp_path: Path) -> None:
    db_path = tmp_path / "ml_e2e.sqlite"
    db_url = f"sqlite:///{db_path.as_posix()}"
    upgrade(db_url)
    sync_engine = create_engine(db_url)
    sync_session_factory = sessionmaker(sync_engine, expire_on_commit=False)

    seller_id = uuid4()
    category_id = uuid4()
    shill_id = uuid4()
    normal_id = uuid4()
    auction_id = uuid4()
    t0 = datetime(2026, 3, 1, 10, 0, tzinfo=UTC)
    t_end = t0 + timedelta(hours=4)

    with sync_session_factory() as s, s.begin():
        # 6 historical auctions with same seller, 0 wins -> high tendency, 0 win_ratio
        for i in range(6):
            h_id = uuid4()
            hs = t0 - timedelta(days=10 - i)
            s.add(
                AuctionProjection(
                    auction_id=h_id,
                    product_id=uuid4(),
                    seller_id=seller_id,
                    category_id=category_id,
                    status="ENDED",
                    starting_price=Decimal("300000"),
                    start_time=hs,
                    end_time=hs + timedelta(hours=4),
                    ended_at=hs + timedelta(hours=4),
                    winner_id=normal_id,
                    created_at=hs,
                    updated_at=hs,
                )
            )
            s.add(
                BidProjection(
                    bid_id=uuid4(),
                    auction_id=h_id,
                    bidder_id=shill_id,
                    amount=Decimal("320000"),
                    aggregate_version=1,
                    occurred_at=hs + timedelta(minutes=20),
                    created_at=hs,
                )
            )

        s.add(
            AuctionProjection(
                auction_id=auction_id,
                product_id=uuid4(),
                seller_id=seller_id,
                category_id=category_id,
                status="ENDED",
                starting_price=Decimal("500000"),
                start_time=t0,
                end_time=t_end,
                ended_at=t_end,
                winner_id=normal_id,
                created_at=t0,
                updated_at=t0,
            )
        )
        # Shill places 4 of 6 bids early & mid-auction
        bid_offsets = [
            (shill_id, 10),
            (normal_id, 40),
            (shill_id, 80),
            (normal_id, 120),
            (shill_id, 150),
            (shill_id, 180),
            (normal_id, 220),
        ]
        for ver, (bidder, mins) in enumerate(bid_offsets, start=1):
            s.add(
                BidProjection(
                    bid_id=uuid4(),
                    auction_id=auction_id,
                    bidder_id=bidder,
                    amount=Decimal(500000 + ver * 20000),
                    aggregate_version=ver,
                    occurred_at=t0 + timedelta(minutes=mins),
                    created_at=t0,
                )
            )
    sync_engine.dispose()

    scorer = PostAuctionFraudScorer(
        model_path=MODEL_PATH,
        card_path=CARD_PATH,
        schema_dir=Path(__file__).resolve().parents[2] / "contracts" / "events",
    )
    assert scorer.artifact is not None
    assert scorer.active_scorer == "random_forest-runtime-v2-45de826-s42"

    event = IntegrationEvent(
        event_id=str(uuid4()),
        event_name="auction.ended",
        schema_version=1,
        occurred_at=t_end.isoformat().replace("+00:00", "Z"),
        producer="auction-service",
        aggregate_id=str(auction_id),
        aggregate_version=1,
        correlation_id=str(uuid4()),
        payload={
            "auctionId": str(auction_id),
            "winnerId": str(normal_id),
            "finalPrice": "640000",
            "endedAt": t_end.isoformat().replace("+00:00", "Z"),
        },
        demo=None,
    )

    try:
        # Send the same event twice -> must stay idempotent!
        async def _run_twice() -> None:
            for _ in range(2):
                with sync_session_factory() as sync_s, sync_s.begin():
                    await scorer.handle_auction_ended(_SyncBackedAsyncSession(sync_s), event)  # type: ignore[arg-type]

        asyncio.run(_run_twice())

        with sync_session_factory() as sync_s:
            scores = sync_s.execute(select(FraudScore)).scalars().all()
            cases = sync_s.execute(select(FraudCase)).scalars().all()
            outbox_rows = sync_s.execute(
                text('SELECT "routingKey", envelope FROM "OutboxEvent"')
            ).all()

            assert len(scores) == 2
            shill_scores = [sc for sc in scores if sc.bidder_id == shill_id]
            assert len(shill_scores) == 1
            assert shill_scores[0].model_version == "random_forest-runtime-v2-45de826-s42"
            assert shill_scores[0].flagged is True

            assert len(cases) == 1
            assert cases[0].bidder_id == shill_id
            assert cases[0].model_version == "random_forest-runtime-v2-45de826-s42"

            assert len(outbox_rows) == 1
            assert outbox_rows[0][0] == "fraud.flagged"
    finally:
        sync_engine.dispose()


def test_scoring_latency_p50_p95() -> None:
    artifact, reason = load_compatible_artifact_with_reason(MODEL_PATH, CARD_PATH)
    assert artifact is not None and reason is None

    t0 = datetime(2026, 3, 1, 10, 0, tzinfo=UTC)
    auc = AuctionMetadata("a1", "s1", "c1", "500000", t0, t0 + timedelta(hours=4))
    bids = [
        BidRecord("e1", "b1", t0 + timedelta(minutes=15)),
        BidRecord("e2", "b2", t0 + timedelta(minutes=60)),
        BidRecord("e3", "b1", t0 + timedelta(minutes=120)),
    ]
    rules_res = extract_runtime_features(
        auction=auc,
        bidder_id="b1",
        stage="post_auction",
        as_of=t0 + timedelta(hours=4),
        bids=bids,
        bidder_history=[],
    )
    ml_res = extract_ml_runtime_features(
        auction=auc,
        bidder_id="b1",
        stage="post_auction",
        as_of=t0 + timedelta(hours=4),
        bids=bids,
        bidder_history=[],
    )

    latencies_ms: list[float] = []
    for _ in range(100):
        start = time.perf_counter()
        decision = score_features(rules_res, artifact, ml_feature_result=ml_res)
        latencies_ms.append((time.perf_counter() - start) * 1000.0)
        assert decision.mode == "model"

    p50 = float(np.percentile(latencies_ms, 50))
    p95 = float(np.percentile(latencies_ms, 95))
    print(f"LATENCY_MS p50={p50:.3f} p95={p95:.3f}")
    assert p95 < 100.0


def test_health_fraud_endpoint_reports_active_model_and_fallback(settings: Settings) -> None:
    s_model = settings.model_copy(
        update={
            "ai_fraud_model_path": MODEL_PATH,
            "ai_fraud_model_card_path": CARD_PATH,
            "ai_consumer_enabled": False,
            "ai_outbox_enabled": False,
            "ai_bootstrap_enabled": False,
            "ai_enrichment_enabled": False,
        }
    )
    with TestClient(create_app(lambda: s_model)) as client:
        resp = client.get("/health/fraud")
    assert resp.status_code == 200
    body = resp.json()
    assert body["activeScorer"] == "random_forest-runtime-v2-45de826-s42"
    assert body["mode"] == "model"
    assert body["schemaVersion"] == ML_SCHEMA_VERSION
    assert body["lastFallbackReason"] is None

    s_fallback = settings.model_copy(
        update={
            "ai_fraud_model_path": Path("nonexistent_model.joblib"),
            "ai_fraud_model_card_path": None,
            "ai_consumer_enabled": False,
            "ai_outbox_enabled": False,
            "ai_bootstrap_enabled": False,
            "ai_enrichment_enabled": False,
        }
    )
    with TestClient(create_app(lambda: s_fallback)) as client:
        resp2 = client.get("/health/fraud")
    assert resp2.status_code == 200
    body2 = resp2.json()
    assert body2["activeScorer"] == RULES_MODEL_VERSION
    assert body2["mode"] == "rules"
    assert body2["lastFallbackReason"] == "missing_model_file"


def test_fraud_and_recommend_do_not_cross_import() -> None:
    app_dir = Path(__file__).resolve().parents[1] / "app"
    for py_file in (app_dir / "fraud").glob("*.py"):
        text = py_file.read_text(encoding="utf-8")
        assert "app.recommend" not in text
    for py_file in (app_dir / "recommend").glob("*.py"):
        text = py_file.read_text(encoding="utf-8")
        assert "app.fraud" not in text
