from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

import numpy as np
import shap
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.fraud.features import (
    ML_SCHEMA_VERSION,
    FeatureVectorResult,
    extract_ml_runtime_features,
    extract_runtime_features,
)
from app.fraud.models import FraudCase
from app.fraud.realtime import (
    DEFAULT_RULE_CONFIG,
    RULES_MODEL_VERSION,
    LoadedModelArtifact,
    RealtimeFraudScorer,
    RuleConfig,
    load_compatible_artifact_with_reason,
    score_features,
)
from app.fraud.reasons import SHAP_REASON_BY_FEATURE
from app.messaging.envelope import IntegrationEvent
from app.messaging.errors import PermanentMessageError
from app.messaging.outbox import build_fraud_flagged_event, enqueue_event
from app.messaging.registry import EventHandlerRegistry
from app.projections.models import AuctionProjection, BidProjection
from app.projections.repository import normalize_uuid, parse_datetime

logger = logging.getLogger("ai_service")

POST_AUCTION_STAGE: Literal["post_auction"] = "post_auction"
MAX_REASONS = 3


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _iso_utc(value: datetime) -> str:
    return _ensure_utc(value).isoformat().replace("+00:00", "Z")


def _feature_vector(
    feature_result: FeatureVectorResult,
    feature_names: tuple[str, ...],
) -> np.ndarray[Any, Any]:
    vector: list[float] = []
    for name in feature_names:
        value = feature_result.features.get(name)
        vector.append(float(value) if value is not None else float("nan"))
    return np.asarray([vector], dtype=np.float64)


def explain_model_reasons(
    artifact: LoadedModelArtifact,
    feature_result: FeatureVectorResult,
) -> tuple[str, ...]:
    """Return up to three positive SHAP feature contributions."""
    estimator = artifact.estimator
    vector = _feature_vector(feature_result, artifact.feature_names)
    if hasattr(estimator, "steps"):
        preprocessor = estimator[:-1]
        estimator = estimator[-1]
        vector = preprocessor.transform(vector)

    explainer = shap.TreeExplainer(estimator)
    raw_values = explainer.shap_values(vector)
    if hasattr(raw_values, "values"):
        raw_values = raw_values.values
    values = np.asarray(raw_values)

    if values.ndim == 3:
        class_index = 1 if values.shape[2] > 1 else 0
        contributions = values[0, :, class_index]
    elif values.ndim == 2:
        contributions = values[0]
    elif values.ndim == 1:
        contributions = values
    else:
        raise ValueError("Unexpected SHAP value dimensions")

    ranked = sorted(
        (
            (float(contribution), feature_name)
            for feature_name, contribution in zip(
                artifact.feature_names,
                contributions,
                strict=True,
            )
            if math.isfinite(float(contribution)) and float(contribution) > 0
        ),
        key=lambda item: item[0],
        reverse=True,
    )
    reasons: list[str] = []
    for _, feature_name in ranked:
        reason = SHAP_REASON_BY_FEATURE[feature_name]
        if reason not in reasons:
            reasons.append(reason)
        if len(reasons) == MAX_REASONS:
            break
    return tuple(reasons)


class PostAuctionFraudScorer:
    def __init__(
        self,
        *,
        artifact: LoadedModelArtifact | None = None,
        model_path: Path | None = None,
        card_path: Path | None = None,
        rule_config: RuleConfig = DEFAULT_RULE_CONFIG,
        enabled: bool = True,
        max_bidders: int = 100,
        shap_timeout_seconds: float = 5.0,
        model_threshold_override: float | None = None,
        schema_dir: Path | None = None,
    ) -> None:
        if artifact is not None:
            resolved_artifact: LoadedModelArtifact | None = artifact
            fallback_reason: str | None = None
        else:
            resolved_artifact, fallback_reason = load_compatible_artifact_with_reason(
                model_path,
                card_path,
                stage=POST_AUCTION_STAGE,
            )
        if resolved_artifact is not None and model_threshold_override is not None:
            resolved_artifact = replace(
                resolved_artifact,
                threshold=model_threshold_override,
            )
        self.artifact = resolved_artifact
        self.last_fallback_reason = fallback_reason
        self.rule_config = rule_config
        self.enabled = enabled
        self.max_bidders = max_bidders
        self.shap_timeout_seconds = shap_timeout_seconds
        self.schema_dir = schema_dir
        self._realtime_scorer = RealtimeFraudScorer()

    @property
    def active_scorer(self) -> str:
        return self.artifact.model_version if self.artifact is not None else RULES_MODEL_VERSION

    async def _load_bidder_ids(
        self,
        session: AsyncSession,
        *,
        auction_id: UUID,
        ended_at: datetime,
    ) -> list[UUID]:
        count_result = await session.execute(
            select(func.count(func.distinct(BidProjection.bidder_id))).where(
                BidProjection.auction_id == auction_id,
                BidProjection.occurred_at <= ended_at,
            )
        )
        total = int(count_result.scalar_one())
        if total == 0:
            return []

        rows = (
            await session.execute(
                select(
                    BidProjection.bidder_id,
                    func.count(BidProjection.bid_id).label("bid_count"),
                )
                .where(
                    BidProjection.auction_id == auction_id,
                    BidProjection.occurred_at <= ended_at,
                )
                .group_by(BidProjection.bidder_id)
                .order_by(
                    func.count(BidProjection.bid_id).desc(),
                    BidProjection.bidder_id.asc(),
                )
                .limit(self.max_bidders)
            )
        ).all()
        bidder_ids = [UUID(str(row.bidder_id)) for row in rows]
        if total > len(bidder_ids):
            logger.warning(
                "fraud_post_auction_bidder_limit_reached",
                extra={
                    "auction_id": str(auction_id),
                    "bidder_count": total,
                    "max_bidders": self.max_bidders,
                },
            )
        return bidder_ids

    async def _persist_case(
        self,
        session: AsyncSession,
        *,
        score_id: UUID,
        auction_id: UUID,
        bidder_id: UUID,
        decision_score: float,
        reasons: tuple[str, ...],
        model_version: str,
        flagged_at: datetime,
    ) -> UUID | None:
        values = {
            "id": uuid4(),
            "fraud_score_id": score_id,
            "auction_id": auction_id,
            "bidder_id": bidder_id,
            "status": "PENDING",
            "score": decision_score,
            "reasons": list(reasons),
            "model_version": model_version,
            "flagged_at": flagged_at,
            "created_at": datetime.now(UTC),
            "updated_at": datetime.now(UTC),
        }
        dialect_name = session.bind.dialect.name if session.bind is not None else "postgresql"
        if dialect_name == "sqlite":
            result = await session.execute(
                sqlite_insert(FraudCase)
                .values(**values)
                .on_conflict_do_nothing()
                .returning(FraudCase.id)
            )
        else:
            result = await session.execute(
                pg_insert(FraudCase)
                .values(**values)
                .on_conflict_do_nothing()
                .returning(FraudCase.id)
            )
        raw_id = result.scalar_one_or_none()
        if raw_id is None:
            return None
        return raw_id if isinstance(raw_id, UUID) else UUID(str(raw_id))

    async def _reasons_for_decision(
        self,
        feature_result: FeatureVectorResult,
        decision_mode: Literal["rules", "model"],
        decision_flagged: bool,
        model_threshold_exceeded: bool,
        fallback_reasons: tuple[str, ...],
    ) -> tuple[str, ...]:
        if (
            decision_mode != "model"
            or not decision_flagged
            or not model_threshold_exceeded
            or self.artifact is None
            or not self.artifact.shap_compatible
        ):
            return fallback_reasons or ("model_threshold_exceeded",)

        try:
            reasons = await asyncio.wait_for(
                asyncio.to_thread(
                    explain_model_reasons,
                    self.artifact,
                    feature_result,
                ),
                timeout=self.shap_timeout_seconds,
            )
        except Exception as error:
            logger.warning(
                "fraud_shap_fallback",
                extra={"reason_type": type(error).__name__},
            )
            return fallback_reasons or ("model_threshold_exceeded",)
        return reasons or fallback_reasons or ("model_threshold_exceeded",)

    async def handle_auction_ended(
        self,
        session: AsyncSession,
        event: IntegrationEvent,
    ) -> None:
        if event.event_name != "auction.ended" or not self.enabled:
            return

        try:
            source_event_id = normalize_uuid(event.event_id)
            aggregate_id = normalize_uuid(event.aggregate_id)
            auction_id = normalize_uuid(event.payload.get("auctionId"))
            ended_at = parse_datetime(event.payload.get("endedAt"))
        except (TypeError, ValueError) as error:
            raise PermanentMessageError("INVALID_AUCTION_ENDED_PAYLOAD") from error
        if aggregate_id != auction_id:
            raise PermanentMessageError("AGGREGATE_ID_MISMATCH")

        projection = await session.get(AuctionProjection, auction_id)
        if projection is None:
            logger.warning(
                "fraud_post_auction_projection_missing",
                extra={"event_id": str(source_event_id), "auction_id": str(auction_id)},
            )
            return
        if projection.status != "ENDED" or projection.ended_at is None:
            logger.warning(
                "fraud_post_auction_projection_not_ended",
                extra={"event_id": str(source_event_id), "auction_id": str(auction_id)},
            )
            return

        projection_ended_at = _ensure_utc(projection.ended_at)
        if projection_ended_at != ended_at:
            logger.warning(
                "fraud_post_auction_stale_event",
                extra={"event_id": str(source_event_id), "auction_id": str(auction_id)},
            )
            return

        bidder_ids = await self._load_bidder_ids(
            session,
            auction_id=auction_id,
            ended_at=ended_at,
        )
        if not bidder_ids:
            logger.info(
                "fraud_post_auction_no_bidders",
                extra={"event_id": str(source_event_id), "auction_id": str(auction_id)},
            )
            return

        scored_count = 0
        created_case_count = 0
        modes: set[str] = set()
        model_versions: set[str] = set()
        for bidder_id in bidder_ids:
            (
                auction_meta,
                bids,
                bidder_history,
                category_peers,
            ) = await self._realtime_scorer.load_scoring_context(
                session,
                auction_id=auction_id,
                bidder_id=bidder_id,
                bid_time=ended_at,
            )
            feature_result = extract_runtime_features(
                auction=auction_meta,
                bidder_id=str(bidder_id),
                stage=POST_AUCTION_STAGE,
                as_of=ended_at,
                bids=bids,
                bidder_history=bidder_history,
                history_is_complete=True,
                category_peer_auctions=category_peers,
            )
            ml_feature_result = (
                extract_ml_runtime_features(
                    auction=auction_meta,
                    bidder_id=str(bidder_id),
                    stage=POST_AUCTION_STAGE,
                    as_of=ended_at,
                    bids=bids,
                    bidder_history=bidder_history,
                    history_is_complete=True,
                    category_peer_auctions=category_peers,
                )
                if self.artifact is not None and self.artifact.schema_version == ML_SCHEMA_VERSION
                else None
            )
            decision = score_features(
                feature_result,
                self.artifact,
                rule_config=self.rule_config,
                ml_feature_result=ml_feature_result,
            )
            if self.artifact is not None and decision.mode == "rules":
                self.last_fallback_reason = "runtime_inference_fallback"
            reasons = await self._reasons_for_decision(
                ml_feature_result if ml_feature_result is not None else feature_result,
                decision.mode,
                decision.flagged,
                decision.score >= decision.threshold,
                decision.reasons,
            )
            persisted = await self._realtime_scorer.persist_fraud_score(
                session,
                source_event_id=source_event_id,
                auction_id=auction_id,
                bidder_id=bidder_id,
                decision=decision,
                stage=POST_AUCTION_STAGE,
            )
            scored_count += 1
            modes.add(decision.mode)
            model_versions.add(decision.model_version)

            if not decision.flagged:
                continue
            if persisted.score_id is None:
                raise RuntimeError("FRAUD_SCORE_ID_UNAVAILABLE")
            case_id = await self._persist_case(
                session,
                score_id=persisted.score_id,
                auction_id=auction_id,
                bidder_id=bidder_id,
                decision_score=decision.score,
                reasons=reasons,
                model_version=decision.model_version,
                flagged_at=ended_at,
            )
            if case_id is None:
                continue
            created_case_count += 1
            fraud_event = build_fraud_flagged_event(
                case_id=str(case_id),
                auction_id=str(auction_id),
                bidder_id=str(bidder_id),
                score=decision.score,
                reasons=list(reasons),
                model_version=decision.model_version,
                flagged_at=_iso_utc(ended_at),
                correlation_id=event.correlation_id,
            )
            if self.schema_dir is None:
                await enqueue_event(session, fraud_event)
            else:
                await enqueue_event(session, fraud_event, schema_dir=self.schema_dir)

        logger.info(
            "fraud_post_auction_completed",
            extra={
                "event_id": str(source_event_id),
                "auction_id": str(auction_id),
                "bidder_count": scored_count,
                "case_count": created_case_count,
                "modes": sorted(modes),
                "model_versions": sorted(model_versions),
            },
        )


def register_post_auction_fraud_handlers(
    registry: EventHandlerRegistry,
    settings: Settings | None = None,
    *,
    scorer: PostAuctionFraudScorer | None = None,
) -> PostAuctionFraudScorer:
    resolved_scorer = scorer or PostAuctionFraudScorer(
        model_path=settings.ai_fraud_model_path if settings is not None else None,
        card_path=settings.ai_fraud_model_card_path if settings is not None else None,
        rule_config=(
            RuleConfig(
                threshold=settings.ai_fraud_rule_threshold,
                tendency_weight=settings.ai_fraud_rule_weight_tendency,
                bidding_ratio_weight=settings.ai_fraud_rule_weight_bidding_ratio,
                winning_ratio_weight=settings.ai_fraud_rule_weight_winning_ratio,
            )
            if settings is not None
            else DEFAULT_RULE_CONFIG
        ),
        enabled=settings.ai_fraud_post_auction_enabled if settings is not None else True,
        max_bidders=(settings.ai_fraud_post_auction_max_bidders if settings is not None else 100),
        shap_timeout_seconds=(
            settings.ai_fraud_shap_timeout_seconds if settings is not None else 5.0
        ),
        model_threshold_override=(
            settings.ai_fraud_model_threshold_override if settings is not None else None
        ),
        schema_dir=settings.ai_event_schema_dir if settings is not None else None,
    )
    registry.register("auction.ended", resolved_scorer.handle_auction_ended)
    return resolved_scorer
