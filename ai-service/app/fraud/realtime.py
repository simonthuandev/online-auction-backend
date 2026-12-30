from __future__ import annotations

import json
import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

import joblib
import numpy as np
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.fraud.features import (
    FEATURE_NAMES,
    MIN_HISTORY_AUCTIONS_FOR_TENDENCY,
    MIN_HISTORY_AUCTIONS_FOR_WINNING,
    MIN_PREFIX_BIDS_FOR_RATIO,
    ML_FEATURE_NAMES,
    ML_FEATURE_UNITS,
    ML_SCHEMA_VERSION,
    UCI_ID_COLUMNS,
    UCI_LABEL_COLUMN,
    AuctionMetadata,
    BidRecord,
    FeatureVectorResult,
    HistoricalAuctionRecord,
    ScoringStage,
    extract_ml_runtime_features,
    extract_runtime_features,
)
from app.fraud.models import FraudScore
from app.fraud.reasons import RULE_REASON_BY_FEATURE
from app.messaging.envelope import IntegrationEvent
from app.messaging.errors import PermanentMessageError
from app.messaging.registry import EventHandlerRegistry
from app.projections.models import AuctionProjection, BidProjection
from app.projections.repository import normalize_uuid, parse_datetime, parse_money

logger = logging.getLogger("ai_service")

RULES_MODEL_VERSION = "rules-v1"
REALTIME_STAGE: Literal["realtime"] = "realtime"
MAX_REASONS = 3
MAX_CATEGORY_PEER_AUCTIONS = 200

TENDENCY_RULE_THRESHOLD = 0.80
BIDDING_RATIO_RULE_THRESHOLD = 0.50
WINNING_RATIO_RULE_THRESHOLD = 0.10

_FORBIDDEN_MODEL_FEATURES = frozenset({*UCI_ID_COLUMNS, UCI_LABEL_COLUMN})


@dataclass(frozen=True)
class RuleEvaluation:
    score: float
    flagged: bool
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class RuleConfig:
    threshold: float
    tendency_weight: float
    bidding_ratio_weight: float
    winning_ratio_weight: float


DEFAULT_RULE_CONFIG = RuleConfig(
    threshold=2 / 3,
    tendency_weight=1 / 3,
    bidding_ratio_weight=1 / 3,
    winning_ratio_weight=1 / 3,
)


@dataclass(frozen=True)
class LoadedModelArtifact:
    model_version: str
    feature_names: tuple[str, ...]
    threshold: float
    handles_missing_values: bool
    estimator: Any
    shap_compatible: bool = False
    schema_version: str = "legacy"


@dataclass(frozen=True)
class RealtimeScoreDecision:
    score: float
    flagged: bool
    reasons: tuple[str, ...]
    features: dict[str, float | None]
    model_version: str
    mode: Literal["rules", "model"]
    threshold: float
    scored_at: datetime


@dataclass(frozen=True)
class PersistedFraudScore:
    score_id: UUID | None
    inserted: bool
    decision: RealtimeScoreDecision


def evaluate_rules(
    feature_result: FeatureVectorResult,
    rule_config: RuleConfig | None = None,
) -> RuleEvaluation:
    """Evaluate D01 realtime fraud rules with minimum support thresholds."""
    config = rule_config or DEFAULT_RULE_CONFIG
    reasons: list[str] = []
    score = 0.0
    features = feature_result.features
    support = feature_result.support

    tendency = features.get("bidder_tendency")
    if (
        tendency is not None
        and support.bidder_history_auctions >= MIN_HISTORY_AUCTIONS_FOR_TENDENCY
        and tendency >= TENDENCY_RULE_THRESHOLD
    ):
        reasons.append(RULE_REASON_BY_FEATURE["bidder_tendency"])
        score += config.tendency_weight

    bidding_ratio = features.get("bidding_ratio")
    if (
        bidding_ratio is not None
        and support.prefix_total_bids >= MIN_PREFIX_BIDS_FOR_RATIO
        and bidding_ratio >= BIDDING_RATIO_RULE_THRESHOLD
    ):
        reasons.append(RULE_REASON_BY_FEATURE["bidding_ratio"])
        score += config.bidding_ratio_weight

    winning_ratio = features.get("winning_ratio")
    if (
        winning_ratio is not None
        and support.bidder_history_auctions >= MIN_HISTORY_AUCTIONS_FOR_WINNING
        and winning_ratio <= WINNING_RATIO_RULE_THRESHOLD
    ):
        reasons.append(RULE_REASON_BY_FEATURE["winning_ratio"])
        score += config.winning_ratio_weight

    rounded_score = round(score, 6)
    flagged = rounded_score >= config.threshold
    return RuleEvaluation(score=rounded_score, flagged=flagged, reasons=tuple(reasons))


def _resolve_model_card_path(model_path: Path, card_path: Path | None) -> Path | None:
    if card_path is not None:
        return card_path if card_path.is_file() else None
    candidates = (
        model_path.with_name(f"{model_path.stem}_card.json"),
        model_path.parent / "model_card.json",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _is_runtime_compatible(card: Mapping[str, Any]) -> bool:
    for key in ("runtime_compatible", "runtimeCompatible"):
        if key in card:
            return card[key] is True
    compat = card.get("runtimeCompatibility")
    if compat is None:
        compat = card.get("runtime_compatibility")
    if not isinstance(compat, Mapping):
        return False
    for key in (
        "compatibleForRuntime",
        "compatible_for_runtime",
        "compatible_for_direct_runtime_inference",
    ):
        if key in compat:
            return compat[key] is True
    return False


def _extract_threshold(card: Mapping[str, Any]) -> float | None:
    for key in (
        "threshold",
        "operatingThreshold",
        "operating_threshold",
        "tunedThreshold",
        "tuned_threshold",
    ):
        if key in card:
            raw = card[key]
            if isinstance(raw, bool) or not isinstance(raw, int | float):
                return None
            value = float(raw)
            if math.isfinite(value) and 0.0 < value < 1.0:
                return value
            return None
    return None


def _extract_feature_names(card: Mapping[str, Any]) -> tuple[str, ...] | None:
    raw = card.get("featureNames")
    if raw is None:
        raw = card.get("feature_names")
    if not isinstance(raw, list) or not raw:
        return None
    names: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str) or item in _FORBIDDEN_MODEL_FEATURES:
            return None
        if item not in FEATURE_NAMES or item in seen:
            return None
        seen.add(item)
        names.append(item)
    if tuple(names) != FEATURE_NAMES:
        return None
    return tuple(names)


def _validate_feature_schema(
    card: Mapping[str, Any],
) -> tuple[tuple[str, ...], str] | None:
    schema = card.get("feature_schema")
    if schema is None:
        schema = card.get("featureSchema")
    if schema is not None:
        if not isinstance(schema, Mapping):
            return None
        if schema.get("schema_version") != ML_SCHEMA_VERSION:
            return None
        raw_features = schema.get("features")
        if not isinstance(raw_features, list) or len(raw_features) != len(ML_FEATURE_NAMES):
            return None
        for idx, expected_name in enumerate(ML_FEATURE_NAMES):
            entry = raw_features[idx]
            if not isinstance(entry, Mapping):
                return None
            if entry.get("name") != expected_name:
                return None
            if entry.get("unit") != ML_FEATURE_UNITS[expected_name]:
                return None
        raw_names = card.get("featureNames")
        if raw_names is None:
            raw_names = card.get("feature_names")
        if raw_names is not None and tuple(raw_names) != ML_FEATURE_NAMES:
            return None
        return ML_FEATURE_NAMES, ML_SCHEMA_VERSION

    legacy_names = _extract_feature_names(card)
    if legacy_names is None:
        return None
    return legacy_names, "legacy"


def load_compatible_artifact_with_reason(
    model_path: Path | None,
    card_path: Path | None = None,
    *,
    stage: ScoringStage = "realtime",
) -> tuple[LoadedModelArtifact | None, str | None]:
    """Load a lightweight joblib classifier and return (artifact, fallback_reason)."""
    if model_path is None:
        return None, "model_path_not_configured"
    if not model_path.is_file():
        logger.warning(
            "fraud_artifact_rejected",
            extra={"reason_type": "missing_model_file"},
        )
        return None, "missing_model_file"

    resolved_card = _resolve_model_card_path(model_path, card_path)
    if resolved_card is None:
        logger.warning(
            "fraud_artifact_rejected",
            extra={"reason_type": "missing_model_card"},
        )
        return None, "missing_model_card"

    try:
        card_data = json.loads(resolved_card.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        reason = type(error).__name__
        logger.warning(
            "fraud_artifact_rejected",
            extra={"reason_type": reason},
        )
        return None, reason

    if not isinstance(card_data, Mapping):
        logger.warning(
            "fraud_artifact_rejected",
            extra={"reason_type": "invalid_model_card_format"},
        )
        return None, "invalid_model_card_format"

    if not _is_runtime_compatible(card_data):
        logger.warning(
            "fraud_artifact_rejected",
            extra={"reason_type": "incompatible_runtime_artifact"},
        )
        return None, "incompatible_runtime_artifact"

    raw_version = card_data.get("model_id")
    if raw_version is None:
        raw_version = card_data.get("modelVersion")
    if raw_version is None:
        raw_version = card_data.get("model_version")
    if (
        not isinstance(raw_version, str)
        or not raw_version.strip()
        or len(raw_version.strip()) > 128
    ):
        logger.warning(
            "fraud_artifact_rejected",
            extra={"reason_type": "invalid_model_version"},
        )
        return None, "invalid_model_version"
    model_version = raw_version.strip()

    supported_stages = card_data.get("supportedStages")
    if supported_stages is None:
        supported_stages = card_data.get("supported_stages")
    if supported_stages is not None:
        if not isinstance(supported_stages, list) or stage not in supported_stages:
            logger.warning(
                "fraud_artifact_rejected",
                extra={"reason_type": "unsupported_stage"},
            )
            return None, "unsupported_stage"

    validated_schema = _validate_feature_schema(card_data)
    if validated_schema is None:
        logger.warning(
            "fraud_artifact_rejected",
            extra={"reason_type": "feature_schema_mismatch"},
        )
        return None, "feature_schema_mismatch"
    feature_names, schema_version = validated_schema

    threshold = _extract_threshold(card_data)
    if threshold is None:
        logger.warning(
            "fraud_artifact_rejected",
            extra={"reason_type": "invalid_threshold"},
        )
        return None, "invalid_threshold"

    raw_handles_missing = card_data.get("handlesMissingValues")
    if raw_handles_missing is None:
        raw_handles_missing = card_data.get("handles_missing_values")
    if raw_handles_missing is None:
        handles_missing = False
    elif isinstance(raw_handles_missing, bool):
        handles_missing = raw_handles_missing
    else:
        logger.warning(
            "fraud_artifact_rejected",
            extra={"reason_type": "invalid_handles_missing_flag"},
        )
        return None, "invalid_handles_missing_flag"

    raw_shap_compatible = card_data.get("shap_compatible")
    if raw_shap_compatible is None:
        raw_shap_compatible = card_data.get("shapCompatible")
    if raw_shap_compatible is None:
        shap_compatible = False
    elif isinstance(raw_shap_compatible, bool):
        shap_compatible = raw_shap_compatible
    else:
        logger.warning(
            "fraud_artifact_rejected",
            extra={"reason_type": "invalid_shap_compatible_flag"},
        )
        return None, "invalid_shap_compatible_flag"

    try:
        estimator = joblib.load(model_path)
    except Exception as error:
        reason = type(error).__name__
        logger.warning(
            "fraud_artifact_rejected",
            extra={"reason_type": reason},
        )
        return None, reason

    if not callable(getattr(estimator, "predict_proba", None)):
        logger.warning(
            "fraud_artifact_rejected",
            extra={"reason_type": "missing_predict_proba"},
        )
        return None, "missing_predict_proba"

    return (
        LoadedModelArtifact(
            model_version=model_version,
            feature_names=feature_names,
            threshold=threshold,
            handles_missing_values=handles_missing,
            estimator=estimator,
            shap_compatible=shap_compatible,
            schema_version=schema_version,
        ),
        None,
    )


def load_compatible_artifact(
    model_path: Path | None,
    card_path: Path | None = None,
    *,
    stage: ScoringStage = "realtime",
) -> LoadedModelArtifact | None:
    """Load a lightweight joblib classifier only when its model card proves runtime parity."""
    artifact, _ = load_compatible_artifact_with_reason(model_path, card_path, stage=stage)
    return artifact


def score_features(
    feature_result: FeatureVectorResult,
    artifact: LoadedModelArtifact | None = None,
    *,
    rule_config: RuleConfig | None = None,
    ml_feature_result: FeatureVectorResult | None = None,
) -> RealtimeScoreDecision:
    """Combine D01 rules with an optional runtime-compatible model artifact."""
    rule_eval = evaluate_rules(feature_result, rule_config)
    resolved_rule_config = rule_config or DEFAULT_RULE_CONFIG
    scored_at = feature_result.as_of or datetime.now(UTC)

    if artifact is None:
        return RealtimeScoreDecision(
            score=rule_eval.score,
            flagged=rule_eval.flagged,
            reasons=rule_eval.reasons,
            features=dict(feature_result.features),
            model_version=RULES_MODEL_VERSION,
            mode="rules",
            threshold=resolved_rule_config.threshold,
            scored_at=scored_at,
        )

    source_features = (
        ml_feature_result.features
        if ml_feature_result is not None and artifact.schema_version == ML_SCHEMA_VERSION
        else feature_result.features
    )

    vector: list[float] = []
    for name in artifact.feature_names:
        val = source_features.get(name)
        if val is None:
            if not artifact.handles_missing_values:
                logger.warning(
                    "fraud_model_missing_feature_fallback",
                    extra={"reason_type": name},
                )
                return RealtimeScoreDecision(
                    score=rule_eval.score,
                    flagged=rule_eval.flagged,
                    reasons=rule_eval.reasons,
                    features=dict(source_features),
                    model_version=RULES_MODEL_VERSION,
                    mode="rules",
                    threshold=resolved_rule_config.threshold,
                    scored_at=scored_at,
                )
            vector.append(float("nan"))
        else:
            vector.append(float(val))

    try:
        probs = artifact.estimator.predict_proba(np.asarray([vector], dtype=np.float64))
        prob = float(probs[0][1])
    except Exception as error:
        logger.warning(
            "fraud_model_inference_fallback",
            extra={"reason_type": type(error).__name__},
        )
        return RealtimeScoreDecision(
            score=rule_eval.score,
            flagged=rule_eval.flagged,
            reasons=rule_eval.reasons,
            features=dict(feature_result.features),
            model_version=RULES_MODEL_VERSION,
            mode="rules",
            threshold=resolved_rule_config.threshold,
            scored_at=scored_at,
        )

    if not math.isfinite(prob) or not 0.0 <= prob <= 1.0:
        logger.warning(
            "fraud_model_inference_fallback",
            extra={"reason_type": "invalid_probability"},
        )
        return RealtimeScoreDecision(
            score=rule_eval.score,
            flagged=rule_eval.flagged,
            reasons=rule_eval.reasons,
            features=dict(feature_result.features),
            model_version=RULES_MODEL_VERSION,
            mode="rules",
            threshold=resolved_rule_config.threshold,
            scored_at=scored_at,
        )

    model_flagged = prob >= artifact.threshold
    flagged = rule_eval.flagged or model_flagged
    reasons = list(rule_eval.reasons)
    if model_flagged and "model_threshold_exceeded" not in reasons and len(reasons) < MAX_REASONS:
        reasons.append("model_threshold_exceeded")

    return RealtimeScoreDecision(
        score=round(prob, 6),
        flagged=flagged,
        reasons=tuple(reasons[:MAX_REASONS]),
        features=dict(feature_result.features),
        model_version=artifact.model_version,
        mode="model",
        threshold=artifact.threshold,
        scored_at=scored_at,
    )


def _ensure_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _ensure_utc_required(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _decimal_to_positive_vnd(value: Decimal | None) -> str | None:
    if value is None or not value.is_finite() or value <= 0:
        return None
    whole = int(value)
    if whole <= 0 or Decimal(whole) != value:
        return None
    return str(whole)


class RealtimeFraudScorer:
    """Scores bid.placed events inside the consumer transaction and persists FraudScore."""

    def __init__(
        self,
        *,
        artifact: LoadedModelArtifact | None = None,
        model_path: Path | None = None,
        card_path: Path | None = None,
    ) -> None:
        if artifact is not None:
            self.artifact: LoadedModelArtifact | None = artifact
            self.last_fallback_reason: str | None = None
        else:
            loaded, reason = load_compatible_artifact_with_reason(model_path, card_path)
            self.artifact = loaded
            self.last_fallback_reason = reason

    @property
    def active_scorer(self) -> str:
        return self.artifact.model_version if self.artifact is not None else RULES_MODEL_VERSION

    async def load_scoring_context(
        self,
        session: AsyncSession,
        *,
        auction_id: UUID,
        bidder_id: UUID,
        bid_time: datetime,
        triggering_bid: BidRecord | None = None,
    ) -> tuple[
        AuctionMetadata,
        list[BidRecord],
        list[HistoricalAuctionRecord],
        list[HistoricalAuctionRecord],
    ]:
        await session.flush()

        projection = await session.get(AuctionProjection, auction_id)
        if projection is None:
            auction_meta = AuctionMetadata(
                auction_id=str(auction_id),
                seller_id=None,
                category_id=None,
                starting_price_vnd=None,
                start_time=None,
                end_time=None,
            )
        else:
            auction_meta = AuctionMetadata(
                auction_id=str(auction_id),
                seller_id=str(projection.seller_id) if projection.seller_id is not None else None,
                category_id=(
                    str(projection.category_id) if projection.category_id is not None else None
                ),
                starting_price_vnd=_decimal_to_positive_vnd(projection.starting_price),
                start_time=_ensure_utc(projection.start_time),
                end_time=_ensure_utc(
                    projection.end_time if projection.end_time is not None else projection.ended_at
                ),
            )

        bid_rows = (
            (
                await session.execute(
                    select(BidProjection).where(
                        BidProjection.auction_id == auction_id,
                        BidProjection.occurred_at <= bid_time,
                    )
                )
            )
            .scalars()
            .all()
        )
        bids: list[BidRecord] = [
            BidRecord(
                event_id=str(row.bid_id),
                bidder_id=str(row.bidder_id),
                bid_time=_ensure_utc_required(row.occurred_at),
                amount_vnd=_decimal_to_positive_vnd(row.amount),
                event_version=row.aggregate_version,
            )
            for row in bid_rows
        ]
        if triggering_bid is not None:
            bids.append(triggering_bid)

        bidder_history: list[HistoricalAuctionRecord] = []
        category_peers: list[HistoricalAuctionRecord] = []

        if auction_meta.start_time is not None:
            hist_rows = (
                await session.execute(
                    select(
                        AuctionProjection.auction_id,
                        AuctionProjection.seller_id,
                        AuctionProjection.category_id,
                        AuctionProjection.start_time,
                        AuctionProjection.ended_at,
                        AuctionProjection.winner_id,
                    )
                    .join(BidProjection, BidProjection.auction_id == AuctionProjection.auction_id)
                    .where(
                        BidProjection.bidder_id == bidder_id,
                        AuctionProjection.auction_id != auction_id,
                        AuctionProjection.status == "ENDED",
                        AuctionProjection.ended_at.is_not(None),
                        AuctionProjection.ended_at < auction_meta.start_time,
                    )
                    .distinct()
                )
            ).all()
            bidder_history = [
                HistoricalAuctionRecord(
                    auction_id=str(row.auction_id),
                    seller_id=str(row.seller_id) if row.seller_id is not None else None,
                    category_id=str(row.category_id) if row.category_id is not None else None,
                    start_time=_ensure_utc(row.start_time),
                    ended_at=_ensure_utc(row.ended_at),
                    winner_id=str(row.winner_id) if row.winner_id is not None else None,
                    bidder_participated=True,
                )
                for row in hist_rows
            ]

            if auction_meta.category_id is not None and auction_meta.end_time is not None:
                peer_rows = (
                    await session.execute(
                        select(
                            AuctionProjection.auction_id,
                            AuctionProjection.seller_id,
                            AuctionProjection.category_id,
                            AuctionProjection.start_time,
                            AuctionProjection.ended_at,
                            AuctionProjection.winner_id,
                        )
                        .where(
                            AuctionProjection.auction_id != auction_id,
                            AuctionProjection.category_id == UUID(auction_meta.category_id),
                            AuctionProjection.status == "ENDED",
                            AuctionProjection.start_time.is_not(None),
                            AuctionProjection.ended_at.is_not(None),
                            AuctionProjection.ended_at < auction_meta.start_time,
                        )
                        .order_by(AuctionProjection.ended_at.desc())
                        .limit(MAX_CATEGORY_PEER_AUCTIONS)
                    )
                ).all()
                if peer_rows:
                    peer_ids = [row.auction_id for row in peer_rows]
                    peer_bid_rows = (
                        await session.execute(
                            select(
                                BidProjection.auction_id,
                                BidProjection.occurred_at,
                            ).where(BidProjection.auction_id.in_(peer_ids))
                        )
                    ).all()
                    bid_times_by_auction: dict[UUID, list[datetime]] = {}
                    for peer_auction_id, occurred_at in peer_bid_rows:
                        bid_times_by_auction.setdefault(peer_auction_id, []).append(
                            _ensure_utc_required(occurred_at)
                        )
                    category_peers = [
                        HistoricalAuctionRecord(
                            auction_id=str(row.auction_id),
                            seller_id=str(row.seller_id) if row.seller_id is not None else None,
                            category_id=(
                                str(row.category_id) if row.category_id is not None else None
                            ),
                            start_time=_ensure_utc(row.start_time),
                            ended_at=_ensure_utc(row.ended_at),
                            winner_id=str(row.winner_id) if row.winner_id is not None else None,
                            bidder_participated=False,
                            bid_times=tuple(bid_times_by_auction.get(row.auction_id, ())),
                        )
                        for row in peer_rows
                    ]

        return auction_meta, bids, bidder_history, category_peers

    async def persist_fraud_score(
        self,
        session: AsyncSession,
        *,
        source_event_id: UUID,
        auction_id: UUID,
        bidder_id: UUID,
        decision: RealtimeScoreDecision,
        stage: ScoringStage = REALTIME_STAGE,
    ) -> PersistedFraudScore:
        values = {
            "id": uuid4(),
            "source_event_id": source_event_id,
            "auction_id": auction_id,
            "bidder_id": bidder_id,
            "stage": stage,
            "score": decision.score,
            "flagged": decision.flagged,
            "reasons": list(decision.reasons),
            "features": dict(decision.features),
            "model_version": decision.model_version,
            "threshold": decision.threshold,
            "mode": decision.mode,
            "scored_at": decision.scored_at,
            "created_at": datetime.now(UTC),
        }
        dialect_name = session.bind.dialect.name if session.bind is not None else "postgresql"
        if dialect_name == "sqlite":
            result = await session.execute(
                sqlite_insert(FraudScore)
                .values(**values)
                .on_conflict_do_nothing()
                .returning(FraudScore.id)
            )
        else:
            result = await session.execute(
                pg_insert(FraudScore)
                .values(**values)
                .on_conflict_do_nothing()
                .returning(FraudScore.id)
            )
        raw_id = result.scalar_one_or_none()
        inserted_id: UUID | None = (
            raw_id if raw_id is None or isinstance(raw_id, UUID) else UUID(str(raw_id))
        )
        if inserted_id is None:
            existing = await session.execute(
                select(FraudScore.id).where(
                    FraudScore.source_event_id == source_event_id,
                    FraudScore.bidder_id == bidder_id,
                    FraudScore.stage == stage,
                )
            )
            existing_id = existing.scalar_one_or_none()
            inserted_id = (
                existing_id
                if existing_id is None or isinstance(existing_id, UUID)
                else UUID(str(existing_id))
            )
        return PersistedFraudScore(
            score_id=inserted_id,
            inserted=inserted_id is not None,
            decision=decision,
        )

    async def handle_bid_placed(
        self,
        session: AsyncSession,
        event: IntegrationEvent,
    ) -> None:
        if event.event_name != "bid.placed":
            return

        source_event_id = normalize_uuid(event.event_id)
        aggregate_id = normalize_uuid(event.aggregate_id)
        auction_id = normalize_uuid(event.payload.get("auctionId"))
        if aggregate_id != auction_id:
            raise PermanentMessageError("AGGREGATE_ID_MISMATCH")

        bidder_id = normalize_uuid(event.payload.get("newBidderId"))
        bid_time = parse_datetime(event.payload.get("bidTime"))
        amount = parse_money(event.payload.get("currentPrice"))

        triggering_bid = BidRecord(
            event_id=str(source_event_id),
            bidder_id=str(bidder_id),
            bid_time=bid_time,
            amount_vnd=_decimal_to_positive_vnd(amount),
            event_version=event.aggregate_version,
        )
        auction_meta, bids, bidder_history, category_peers = await self.load_scoring_context(
            session,
            auction_id=auction_id,
            bidder_id=bidder_id,
            bid_time=bid_time,
            triggering_bid=triggering_bid,
        )
        feature_result = extract_runtime_features(
            auction=auction_meta,
            bidder_id=str(bidder_id),
            stage=REALTIME_STAGE,
            as_of=bid_time,
            bids=bids,
            bidder_history=bidder_history,
            history_is_complete=True,
            category_peer_auctions=category_peers,
            cutoff_event_version=event.aggregate_version,
        )
        ml_feature_result = (
            extract_ml_runtime_features(
                auction=auction_meta,
                bidder_id=str(bidder_id),
                stage=REALTIME_STAGE,
                as_of=bid_time,
                bids=bids,
                bidder_history=bidder_history,
                history_is_complete=True,
                category_peer_auctions=category_peers,
                cutoff_event_version=event.aggregate_version,
            )
            if self.artifact is not None and self.artifact.schema_version == ML_SCHEMA_VERSION
            else None
        )
        decision = score_features(
            feature_result,
            self.artifact,
            ml_feature_result=ml_feature_result,
        )
        if self.artifact is not None and decision.mode == "rules":
            self.last_fallback_reason = "runtime_inference_fallback"
        persisted = await self.persist_fraud_score(
            session,
            source_event_id=source_event_id,
            auction_id=auction_id,
            bidder_id=bidder_id,
            decision=decision,
            stage=REALTIME_STAGE,
        )
        logger.info(
            "fraud_score_recorded",
            extra={
                "event_id": str(source_event_id),
                "auction_id": str(auction_id),
                "model_version": decision.model_version,
                "stage": REALTIME_STAGE,
                "flagged": decision.flagged,
                "inserted": persisted.inserted,
            },
        )


def register_realtime_fraud_handlers(
    registry: EventHandlerRegistry,
    settings: Settings | None = None,
    *,
    scorer: RealtimeFraudScorer | None = None,
) -> RealtimeFraudScorer:
    """Register F15 realtime scoring on bid.placed after projection handlers."""
    resolved_scorer = scorer or RealtimeFraudScorer(
        model_path=settings.ai_fraud_model_path if settings is not None else None,
        card_path=settings.ai_fraud_model_card_path if settings is not None else None,
    )
    registry.register("bid.placed", resolved_scorer.handle_bid_placed)
    return resolved_scorer
