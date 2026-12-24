"""Run the deterministic E5 fraud experiment on the F14 simulator."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import platform
import statistics
import subprocess
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast

import joblib
import lightgbm
import numpy as np
import shap
import sklearn
from numpy.typing import NDArray
from sklearn.metrics import average_precision_score, f1_score, precision_score, recall_score

from app.fraud.features import extract_runtime_features
from app.fraud.realtime import (
    LoadedModelArtifact,
    RuleConfig,
    load_compatible_artifact,
    score_features,
)
from app.simulate.fraud import FraudSimulationConfig, simulate_fraud_dataset

ExperimentMode = Literal["rules", "model"]
ScenarioName = Literal[
    "solo_shill",
    "colluding_pair",
    "adaptive_shill",
    "suspicious_legit",
    "normal_legit",
]

SCENARIOS: tuple[ScenarioName, ...] = (
    "solo_shill",
    "colluding_pair",
    "adaptive_shill",
    "suspicious_legit",
    "normal_legit",
)
CONFIG_SCHEMA_VERSION = 1
DEFAULT_CONFIG_PATH = Path(__file__).with_name("e5_config.json")
DEFAULT_OUTPUT_PATH = Path(__file__).parents[2] / "results" / "fraud_e5.csv"

CSV_FIELDNAMES: tuple[str, ...] = (
    "experiment",
    "data_source",
    "row_type",
    "scenario",
    "mode",
    "modelVersion",
    "rulesVersion",
    "seed",
    "seed_count",
    "auction_count",
    "bidder_count",
    "pair_count",
    "positive_count",
    "negative_count",
    "tp",
    "fp",
    "tn",
    "fn",
    "recall",
    "fpr",
    "precision",
    "f1",
    "pr_auc",
    "recall_mean",
    "recall_std",
    "fpr_mean",
    "fpr_std",
    "precision_mean",
    "precision_std",
    "f1_mean",
    "f1_std",
    "pr_auc_mean",
    "pr_auc_std",
    "score_min",
    "score_max",
    "score_mean",
    "score_std",
    "score_q25",
    "score_q50",
    "score_q75",
    "score_p95",
    "case_count",
    "cases_per_auction_mean",
    "cases_per_auction_max",
    "detection_stage",
    "detection_latency_seconds_mean",
    "detection_latency_seconds_max",
    "reason_counts",
    "threshold",
    "threshold_source",
    "feature_mode",
    "successive_outbidding_null",
    "commit_hash",
    "config_hash",
    "library_versions",
    "after_fix",
    "config_schema_version",
    "model_artifact_path",
    "model_card_path",
    "isolation_note",
)


@dataclass(frozen=True)
class E5Config:
    seeds: tuple[int, ...]
    history_days: int
    eval_days: int
    start_at: datetime
    mode: ExperimentMode
    model_path: Path | None
    model_card_path: Path | None
    after_fix: bool
    rules_version: str
    rule_config: RuleConfig

    def to_payload(self) -> dict[str, object]:
        return {
            "schemaVersion": CONFIG_SCHEMA_VERSION,
            "seeds": list(self.seeds),
            "historyDays": self.history_days,
            "evalDays": self.eval_days,
            "startAt": self.start_at.isoformat().replace("+00:00", "Z"),
            "mode": self.mode,
            "modelPath": str(self.model_path) if self.model_path is not None else None,
            "modelCardPath": (
                str(self.model_card_path) if self.model_card_path is not None else None
            ),
            "afterFix": self.after_fix,
            "rules": {
                "version": self.rules_version,
                "threshold": self.rule_config.threshold,
                "tendencyWeight": self.rule_config.tendency_weight,
                "biddingRatioWeight": self.rule_config.bidding_ratio_weight,
                "winningRatioWeight": self.rule_config.winning_ratio_weight,
            },
        }


@dataclass(frozen=True)
class PairEvaluation:
    scenario: ScenarioName
    auction_id: str
    bidder_id: str
    is_shill: int
    score: float
    flagged: bool
    reasons: tuple[str, ...]
    ended_at: datetime
    last_bid_at: datetime


@dataclass(frozen=True)
class MetricValues:
    auction_count: int
    bidder_count: int
    pair_count: int
    positive_count: int
    negative_count: int
    tp: int
    fp: int
    tn: int
    fn: int
    recall: float | None
    fpr: float | None
    precision: float
    f1: float
    pr_auc: float
    score_min: float
    score_max: float
    score_mean: float
    score_std: float
    score_q25: float
    score_q50: float
    score_q75: float
    score_p95: float
    case_count: int
    cases_per_auction_mean: float
    cases_per_auction_max: int
    detection_latency_seconds_mean: float
    detection_latency_seconds_max: float
    reason_counts: dict[str, int]


def _parse_datetime(raw: object) -> datetime:
    if not isinstance(raw, str):
        raise ValueError("startAt must be an ISO 8601 string")
    value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("startAt must include a timezone offset")
    return value.astimezone(UTC)


def _positive_int(raw: object, *, field: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        raise ValueError(f"{field} must be a positive integer")
    return raw


def _number(raw: object, *, field: str) -> float:
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        raise ValueError(f"{field} must be a number")
    value = float(raw)
    if not np.isfinite(value):
        raise ValueError(f"{field} must be finite")
    return value


def load_e5_config(path: Path) -> E5Config:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("E5 config must be a JSON object")
    if payload.get("schemaVersion") != CONFIG_SCHEMA_VERSION:
        raise ValueError("unsupported E5 config schemaVersion")

    raw_seeds = payload.get("seeds")
    if not isinstance(raw_seeds, list) or not raw_seeds:
        raise ValueError("seeds must be a non-empty array")
    seeds = tuple(_positive_int(value, field="seed") for value in raw_seeds)
    if len(set(seeds)) != len(seeds):
        raise ValueError("seeds must be unique")

    history_days = _positive_int(payload.get("historyDays"), field="historyDays")
    eval_days = _positive_int(payload.get("evalDays"), field="evalDays")
    if history_days < 10:
        raise ValueError("historyDays must be at least 10")
    if eval_days < 3:
        raise ValueError("evalDays must be at least 3")

    mode = payload.get("mode")
    if mode not in {"rules", "model"}:
        raise ValueError("mode must be rules or model")

    raw_model_path = payload.get("modelPath")
    raw_card_path = payload.get("modelCardPath")
    model_path = Path(raw_model_path) if isinstance(raw_model_path, str) else None
    card_path = Path(raw_card_path) if isinstance(raw_card_path, str) else None
    if mode == "model" and (model_path is None or card_path is None):
        raise ValueError("model mode requires modelPath and modelCardPath")

    rules = payload.get("rules")
    if not isinstance(rules, dict):
        raise ValueError("rules must be an object")
    rules_version = rules.get("version")
    if not isinstance(rules_version, str) or not rules_version:
        raise ValueError("rules.version must be a non-empty string")
    threshold = _number(rules.get("threshold"), field="rules.threshold")
    tendency = _number(rules.get("tendencyWeight"), field="rules.tendencyWeight")
    bidding_ratio = _number(
        rules.get("biddingRatioWeight"),
        field="rules.biddingRatioWeight",
    )
    winning_ratio = _number(
        rules.get("winningRatioWeight"),
        field="rules.winningRatioWeight",
    )
    if not 0.0 < threshold < 1.0:
        raise ValueError("rules.threshold must be in (0,1)")
    weights = (tendency, bidding_ratio, winning_ratio)
    if any(value < 0.0 for value in weights) or not np.isclose(sum(weights), 1.0):
        raise ValueError("rule weights must be nonnegative and sum to 1")

    after_fix = payload.get("afterFix")
    if not isinstance(after_fix, bool):
        raise ValueError("afterFix must be a boolean")

    return E5Config(
        seeds=seeds,
        history_days=history_days,
        eval_days=eval_days,
        start_at=_parse_datetime(payload.get("startAt")),
        mode=cast(ExperimentMode, mode),
        model_path=model_path,
        model_card_path=card_path,
        after_fix=after_fix,
        rules_version=rules_version,
        rule_config=RuleConfig(
            threshold=threshold,
            tendency_weight=tendency,
            bidding_ratio_weight=bidding_ratio,
            winning_ratio_weight=winning_ratio,
        ),
    )


def _git_commit() -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    )
    commit = result.stdout.strip()
    if not commit:
        raise RuntimeError("git rev-parse HEAD returned an empty commit")
    return commit


def _library_versions() -> dict[str, str]:
    return {
        "python": platform.python_version(),
        "numpy": np.__version__,
        "scikit_learn": sklearn.__version__,
        "lightgbm": lightgbm.__version__,
        "joblib": joblib.__version__,
        "shap": shap.__version__,
    }


def _config_hash(config: E5Config) -> str:
    encoded = json.dumps(
        config.to_payload(),
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _percentile(values: NDArray[np.float64], percentile: float) -> float:
    return float(np.percentile(values, percentile))


def compute_metrics(pairs: Sequence[PairEvaluation]) -> MetricValues:
    if not pairs:
        raise ValueError("cannot compute metrics for an empty pair list")

    y_true = np.asarray([pair.is_shill for pair in pairs], dtype=np.int64)
    predictions = np.asarray([pair.flagged for pair in pairs], dtype=np.int64)
    scores = np.asarray([pair.score for pair in pairs], dtype=np.float64)
    tp = int(np.sum((y_true == 1) & (predictions == 1)))
    fp = int(np.sum((y_true == 0) & (predictions == 1)))
    tn = int(np.sum((y_true == 0) & (predictions == 0)))
    fn = int(np.sum((y_true == 1) & (predictions == 0)))
    positive_count = int(np.sum(y_true == 1))
    negative_count = int(np.sum(y_true == 0))

    recall = float(recall_score(y_true, predictions, zero_division=0)) if positive_count else None
    fpr = float(fp / (fp + tn)) if fp + tn else None
    precision = float(precision_score(y_true, predictions, zero_division=0))
    f1 = float(f1_score(y_true, predictions, zero_division=0))
    pr_auc = (
        float(average_precision_score(y_true, scores))
        if positive_count and negative_count
        else (1.0 if positive_count else 0.0)
    )

    cases_by_auction = Counter(pair.auction_id for pair in pairs if pair.flagged)
    case_count = sum(cases_by_auction.values())
    auction_count = len({pair.auction_id for pair in pairs})
    cases_per_auction = [
        cases_by_auction.get(auction_id, 0) for auction_id in {pair.auction_id for pair in pairs}
    ]
    latencies = [
        (pair.ended_at - pair.last_bid_at).total_seconds() for pair in pairs if pair.flagged
    ]
    reasons = Counter(reason for pair in pairs for reason in pair.reasons)

    return MetricValues(
        auction_count=auction_count,
        bidder_count=len({pair.bidder_id for pair in pairs}),
        pair_count=len(pairs),
        positive_count=positive_count,
        negative_count=negative_count,
        tp=tp,
        fp=fp,
        tn=tn,
        fn=fn,
        recall=recall,
        fpr=fpr,
        precision=precision,
        f1=f1,
        pr_auc=pr_auc,
        score_min=float(np.min(scores)),
        score_max=float(np.max(scores)),
        score_mean=float(np.mean(scores)),
        score_std=float(np.std(scores)),
        score_q25=_percentile(scores, 25),
        score_q50=_percentile(scores, 50),
        score_q75=_percentile(scores, 75),
        score_p95=_percentile(scores, 95),
        case_count=case_count,
        cases_per_auction_mean=float(statistics.mean(cases_per_auction)),
        cases_per_auction_max=max(cases_per_auction),
        detection_latency_seconds_mean=float(statistics.mean(latencies)) if latencies else 0.0,
        detection_latency_seconds_max=max(latencies, default=0.0),
        reason_counts=dict(sorted(reasons.items())),
    )


def evaluate_seed(
    config: E5Config,
    seed: int,
    *,
    artifact: LoadedModelArtifact | None = None,
) -> tuple[PairEvaluation, ...]:
    dataset = simulate_fraud_dataset(
        FraudSimulationConfig(
            seed=seed,
            history_days=config.history_days,
            eval_days=config.eval_days,
            start_at=config.start_at,
        )
    )
    auctions = {auction.auction_id: auction for auction in dataset.auctions}
    seen: set[tuple[str, str]] = set()
    evaluations: list[PairEvaluation] = []

    for label in dataset.labels:
        pair = (label.auction_id, label.bidder_id)
        if label.split != "evaluation" or pair in seen:
            continue
        seen.add(pair)
        auction = auctions[label.auction_id]
        feature_result = extract_runtime_features(
            auction=auction.to_auction_metadata(),
            bidder_id=label.bidder_id,
            stage="post_auction",
            as_of=auction.ended_at,
            bids=dataset.bids_for_auction(auction.auction_id),
            bidder_history=dataset.history_for_bidder(label.bidder_id),
            history_is_complete=True,
            category_peer_auctions=dataset.category_peers(auction.category_id),
        )
        decision = score_features(
            feature_result,
            artifact,
            rule_config=config.rule_config,
        )
        if decision.mode != config.mode:
            raise ValueError(
                f"E5 {config.mode} mode received a {decision.mode} decision "
                f"for seed {seed}, auction {label.auction_id}, bidder {label.bidder_id}"
            )
        bidder_bids = [
            bid
            for bid in dataset.bids_for_auction(auction.auction_id)
            if bid.bidder_id == label.bidder_id
        ]
        evaluations.append(
            PairEvaluation(
                scenario=cast(ScenarioName, label.scenario),
                auction_id=label.auction_id,
                bidder_id=label.bidder_id,
                is_shill=label.is_shill,
                score=decision.score,
                flagged=decision.flagged,
                reasons=decision.reasons,
                ended_at=auction.ended_at,
                last_bid_at=max(bid.bid_time for bid in bidder_bids),
            )
        )
    return tuple(evaluations)


def _metric_row(
    *,
    metric: MetricValues,
    config: E5Config,
    seed: int | Literal["aggregate"],
    scenario: ScenarioName | Literal["all"],
    row_type: Literal["seed", "aggregate"],
    model_version: str,
    commit_hash: str,
    config_hash: str,
    library_versions: dict[str, str],
    threshold: float,
    aggregate_metrics: dict[str, tuple[float, float]] | None = None,
) -> dict[str, str]:
    aggregate_metrics = aggregate_metrics

    def aggregate_value(field: str) -> str:
        if aggregate_metrics is None:
            return ""
        value = aggregate_metrics[field]
        return f"{value[0]:.12g}"

    def aggregate_std(field: str) -> str:
        if aggregate_metrics is None:
            return ""
        value = aggregate_metrics[field]
        return f"{value[1]:.12g}"

    return {
        "experiment": "E5",
        "data_source": "simulator",
        "row_type": row_type,
        "scenario": scenario,
        "mode": config.mode,
        "modelVersion": model_version,
        "rulesVersion": config.rules_version,
        "seed": str(seed),
        "seed_count": str(len(config.seeds)),
        "auction_count": str(metric.auction_count),
        "bidder_count": str(metric.bidder_count),
        "pair_count": str(metric.pair_count),
        "positive_count": str(metric.positive_count),
        "negative_count": str(metric.negative_count),
        "tp": str(metric.tp),
        "fp": str(metric.fp),
        "tn": str(metric.tn),
        "fn": str(metric.fn),
        "recall": "" if metric.recall is None else f"{metric.recall:.12g}",
        "fpr": "" if metric.fpr is None else f"{metric.fpr:.12g}",
        "precision": f"{metric.precision:.12g}",
        "f1": f"{metric.f1:.12g}",
        "pr_auc": f"{metric.pr_auc:.12g}",
        "recall_mean": aggregate_value("recall"),
        "recall_std": aggregate_std("recall"),
        "fpr_mean": aggregate_value("fpr"),
        "fpr_std": aggregate_std("fpr"),
        "precision_mean": aggregate_value("precision"),
        "precision_std": aggregate_std("precision"),
        "f1_mean": aggregate_value("f1"),
        "f1_std": aggregate_std("f1"),
        "pr_auc_mean": aggregate_value("pr_auc"),
        "pr_auc_std": aggregate_std("pr_auc"),
        "score_min": f"{metric.score_min:.12g}",
        "score_max": f"{metric.score_max:.12g}",
        "score_mean": f"{metric.score_mean:.12g}",
        "score_std": f"{metric.score_std:.12g}",
        "score_q25": f"{metric.score_q25:.12g}",
        "score_q50": f"{metric.score_q50:.12g}",
        "score_q75": f"{metric.score_q75:.12g}",
        "score_p95": f"{metric.score_p95:.12g}",
        "case_count": str(metric.case_count),
        "cases_per_auction_mean": f"{metric.cases_per_auction_mean:.12g}",
        "cases_per_auction_max": str(metric.cases_per_auction_max),
        "detection_stage": "post_auction",
        "detection_latency_seconds_mean": (f"{metric.detection_latency_seconds_mean:.12g}"),
        "detection_latency_seconds_max": f"{metric.detection_latency_seconds_max:.12g}",
        "reason_counts": json.dumps(metric.reason_counts, sort_keys=True),
        "threshold": f"{threshold:.12g}",
        "threshold_source": ("artifact_metadata" if config.mode == "model" else "rules_config"),
        "feature_mode": "runtime",
        "successive_outbidding_null": "true",
        "commit_hash": commit_hash,
        "config_hash": config_hash,
        "library_versions": json.dumps(library_versions, sort_keys=True),
        "after_fix": str(config.after_fix).lower(),
        "config_schema_version": str(CONFIG_SCHEMA_VERSION),
        "model_artifact_path": str(config.model_path) if config.model_path else "",
        "model_card_path": str(config.model_card_path) if config.model_card_path else "",
        "isolation_note": ("Synthetic simulator only; never mix or infer UCI/user performance."),
    }


def _aggregate_values(metrics: Sequence[MetricValues], field: str) -> tuple[float, float]:
    values = [value for metric in metrics if (value := getattr(metric, field)) is not None]
    if not values:
        return 0.0, 0.0
    return float(statistics.mean(values)), float(statistics.pstdev(values))


def build_e5_rows(
    config: E5Config,
    *,
    seed_evaluations: dict[int, tuple[PairEvaluation, ...]],
    model_version: str,
    commit_hash: str,
    config_hash: str,
    library_versions: dict[str, str],
    threshold: float,
) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    scenario_names: tuple[ScenarioName | Literal["all"], ...] = (*SCENARIOS, "all")
    seed_metrics: dict[tuple[ScenarioName | Literal["all"], int], MetricValues] = {}

    for seed in config.seeds:
        pairs = seed_evaluations[seed]
        for scenario in scenario_names:
            subset = (
                pairs
                if scenario == "all"
                else tuple(pair for pair in pairs if pair.scenario == scenario)
            )
            metric = compute_metrics(subset)
            seed_metrics[(scenario, seed)] = metric
            rows.append(
                _metric_row(
                    metric=metric,
                    config=config,
                    seed=seed,
                    scenario=scenario,
                    row_type="seed",
                    model_version=model_version,
                    commit_hash=commit_hash,
                    config_hash=config_hash,
                    library_versions=library_versions,
                    threshold=threshold,
                )
            )

    for scenario in scenario_names:
        metrics = [seed_metrics[(scenario, seed)] for seed in config.seeds]
        aggregate = compute_metrics(
            tuple(
                pair
                for seed in config.seeds
                for pair in seed_evaluations[seed]
                if scenario == "all" or pair.scenario == scenario
            )
        )
        aggregate_values = {
            field: _aggregate_values(metrics, field)
            for field in ("recall", "fpr", "precision", "f1", "pr_auc")
        }
        rows.append(
            _metric_row(
                metric=aggregate,
                config=config,
                seed="aggregate",
                scenario=scenario,
                row_type="aggregate",
                model_version=model_version,
                commit_hash=commit_hash,
                config_hash=config_hash,
                library_versions=library_versions,
                threshold=threshold,
                aggregate_metrics=aggregate_values,
            )
        )
    return rows


def run_e5(
    config: E5Config,
    *,
    output_path: Path,
    git_commit: str | None = None,
) -> list[dict[str, str]]:
    artifact: LoadedModelArtifact | None = None
    model_version = config.rules_version
    threshold = config.rule_config.threshold
    if config.mode == "model":
        if config.model_path is None or config.model_card_path is None:
            raise ValueError("model mode requires modelPath and modelCardPath")
        artifact = load_compatible_artifact(config.model_path, config.model_card_path)
        if artifact is None:
            raise ValueError("runtime-compatible model artifact is unavailable")
        model_version = artifact.model_version
        threshold = artifact.threshold

    seed_evaluations = {
        seed: evaluate_seed(config, seed, artifact=artifact) for seed in config.seeds
    }
    commit_hash = git_commit or _git_commit()
    rows = build_e5_rows(
        config,
        seed_evaluations=seed_evaluations,
        model_version=model_version,
        commit_hash=commit_hash,
        config_hash=_config_hash(config),
        library_versions=_library_versions(),
        threshold=threshold,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDNAMES, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return rows


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUTPUT_PATH)
    parser.add_argument("--seeds", nargs="+", type=int)
    parser.add_argument("--mode", choices=("rules", "model"))
    parser.add_argument("--model-path", type=Path)
    parser.add_argument("--model-card", type=Path)
    parser.add_argument("--after-fix", action="store_true")
    parser.add_argument("--git-commit")
    args = parser.parse_args(argv)

    try:
        config = load_e5_config(args.config)
        effective_config = config
        if args.seeds:
            effective_config = replace(effective_config, seeds=tuple(args.seeds))
        if args.mode:
            effective_config = replace(
                effective_config,
                mode=cast(ExperimentMode, args.mode),
            )
        if args.model_path:
            effective_config = replace(
                effective_config,
                model_path=args.model_path,
            )
        if args.model_card:
            effective_config = replace(
                effective_config,
                model_card_path=args.model_card,
            )
        if args.after_fix:
            effective_config = replace(effective_config, after_fix=True)
        if effective_config.mode == "model" and (
            effective_config.model_path is None or effective_config.model_card_path is None
        ):
            raise ValueError("model mode requires modelPath and modelCardPath")
        run_e5(effective_config, output_path=args.out, git_commit=args.git_commit)
    except (OSError, ValueError, json.JSONDecodeError, subprocess.SubprocessError) as error:
        parser.error(str(error))
    print(f"E5 complete: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
