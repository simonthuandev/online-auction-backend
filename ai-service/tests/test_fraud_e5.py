from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.fraud.realtime import DEFAULT_RULE_CONFIG, LoadedModelArtifact, RuleConfig
from fraud.e5 import (
    DEFAULT_CONFIG_PATH,
    E5Config,
    PairEvaluation,
    compute_metrics,
    evaluate_seed,
    load_e5_config,
    run_e5,
)


def _pair(
    *,
    is_shill: int,
    flagged: bool,
    score: float,
    auction_id: str,
    bidder_id: str,
) -> PairEvaluation:
    ended_at = datetime(2026, 2, 1, 12, tzinfo=UTC)
    return PairEvaluation(
        scenario="solo_shill",
        auction_id=auction_id,
        bidder_id=bidder_id,
        is_shill=is_shill,
        score=score,
        flagged=flagged,
        reasons=("high_seller_concentration",) if flagged else (),
        ended_at=ended_at,
        last_bid_at=ended_at - timedelta(minutes=5),
    )


def _config(*, mode: str = "rules") -> E5Config:
    return E5Config(
        seeds=(42,),
        history_days=10,
        eval_days=3,
        start_at=datetime(2026, 2, 1, tzinfo=UTC),
        mode=mode,  # type: ignore[arg-type]
        model_path=None,
        model_card_path=None,
        after_fix=False,
        rules_version="rules-v1",
        rule_config=RuleConfig(
            threshold=2 / 3,
            tendency_weight=1 / 3,
            bidding_ratio_weight=1 / 3,
            winning_ratio_weight=1 / 3,
        ),
    )


def test_compute_metrics_matches_hand_example() -> None:
    metrics = compute_metrics(
        (
            _pair(
                is_shill=1,
                flagged=True,
                score=0.9,
                auction_id="a1",
                bidder_id="b1",
            ),
            _pair(
                is_shill=1,
                flagged=False,
                score=0.1,
                auction_id="a2",
                bidder_id="b2",
            ),
            _pair(
                is_shill=0,
                flagged=True,
                score=0.8,
                auction_id="a3",
                bidder_id="b3",
            ),
            _pair(
                is_shill=0,
                flagged=False,
                score=0.2,
                auction_id="a4",
                bidder_id="b4",
            ),
        )
    )

    assert metrics.tp == 1
    assert metrics.fp == 1
    assert metrics.tn == 1
    assert metrics.fn == 1
    assert metrics.recall == pytest.approx(0.5)
    assert metrics.fpr == pytest.approx(0.5)
    assert metrics.precision == pytest.approx(0.5)
    assert metrics.f1 == pytest.approx(0.5)
    assert metrics.pr_auc == pytest.approx(3 / 4)


def test_e5_seed_evaluation_covers_five_scenarios_and_is_deterministic() -> None:
    config = _config()
    first = evaluate_seed(config, 42)
    second = evaluate_seed(config, 42)

    assert first == second
    assert {pair.scenario for pair in first} == {
        "solo_shill",
        "colluding_pair",
        "adaptive_shill",
        "suspicious_legit",
        "normal_legit",
    }
    assert all(pair.ended_at >= pair.last_bid_at for pair in first)


def test_run_e5_writes_same_csv_for_same_seed(tmp_path: Path) -> None:
    config = _config()
    first = tmp_path / "first.csv"
    second = tmp_path / "second.csv"

    run_e5(config, output_path=first, git_commit="fixed-commit")
    run_e5(config, output_path=second, git_commit="fixed-commit")

    assert first.read_bytes() == second.read_bytes()
    assert b"data_source" in first.read_bytes()
    assert b"scenario" in first.read_bytes()
    assert b"simulator" in first.read_bytes()


def test_model_mode_requires_runtime_compatible_artifact(tmp_path: Path) -> None:
    config = replace(_config(mode="model"), model_path=None, model_card_path=None)
    with pytest.raises(ValueError, match="modelPath"):
        run_e5(config, output_path=tmp_path / "model.csv", git_commit="fixed-commit")


@pytest.mark.parametrize("fails", [False, True])
def test_model_mode_preserves_score_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    class Estimator:
        def predict_proba(self, features: object) -> list[list[float]]:
            if fails:
                raise RuntimeError("simulated inference failure")
            return [[0.1, 0.9]]

    artifact = LoadedModelArtifact(
        "test-model", ("bidder_tendency",), 0.8, True, Estimator()
    )
    monkeypatch.setattr("fraud.e5.load_compatible_artifact", lambda *_: artifact)
    config = replace(
        _config(mode="model"),
        model_path=tmp_path / "model.joblib",
        model_card_path=tmp_path / "model.json",
    )
    output = tmp_path / "model.csv"
    if fails:
        output.write_text("previous result", encoding="utf-8")
        with pytest.raises(ValueError, match="E5 model mode received a rules decision"):
            run_e5(config, output_path=output, git_commit="fixed-commit")
        assert output.read_text(encoding="utf-8") == "previous result"
    else:
        rows = run_e5(config, output_path=output, git_commit="fixed-commit")
        assert {row["mode"] for row in rows} == {"model"}
        assert {row["modelVersion"] for row in rows} == {"test-model"}


def test_default_e5_config_matches_runtime_rule_defaults() -> None:
    config = load_e5_config(DEFAULT_CONFIG_PATH)

    assert config.rule_config == DEFAULT_RULE_CONFIG
