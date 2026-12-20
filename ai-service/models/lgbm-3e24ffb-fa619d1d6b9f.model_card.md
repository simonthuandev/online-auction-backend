# lightgbm model card

- Model version: `lgbm-3e24ffb-fa619d1d6b9f`
- Experiment: `E3`
- Data: `data/uci_shill_bidding.csv` (6321 rows)

## Purpose and scope

Offline fraud-model comparison for UCI Shill Bidding. This model is not
validated for direct runtime inference because UCI units and runtime v1
availability differ.

## Evaluation

- Split: 5-fold `GroupKFold` by `Auction_ID` with E1 fingerprint parity.
- OOF PR-AUC: `0.995555`
- OOF ROC-AUC: `0.997684`
- OOF precision/recall/F1: `0.99403` / `0.986667` / `0.990335`
- Operating threshold: `0.964126` selected by OOF max-F1.

## Runtime compatibility

- `runtime_compatible`: `False`
- Reason: E1 baseline is trained on normalized UCI Shill Bidding features; runtime_v1 differs in unit/scale or availability on 5 of 9 features.
- `successive_outbidding` is null in runtime v1. The runtime-simulated
  evaluation sets it to null and uses the fold-local median imputer.
- Runtime-simulated OOF PR-AUC: `0.561622`
- Runtime-simulated OOF ROC-AUC: `0.937983`
- Runtime-simulated OOF precision/recall/F1: `0.0` / `0.0` / `0.0`
- `shap_compatible`: `True`

## Features

The model uses the 9 canonical features in `app/fraud/features.py` order:

- `bidder_tendency`
- `bidding_ratio`
- `successive_outbidding`
- `last_bidding`
- `auction_bids`
- `auction_starting_price`
- `early_bidding`
- `winning_ratio`
- `auction_duration`

## Limitations and risks

- UCI is offline auction data, not production auction telemetry.
- Unit/scale mismatches exist for several runtime features.
- Runtime v1 provides no successive-outbidding signal.
- Class imbalance, distribution shift, and threshold transfer risk remain.
- This artifact is for offline comparison; F15/F17 must honor the
  `runtime_compatible` flag and fall back to rules when false.

## Artifact verification

- Clean-process reload: `True`
- Artifact size: `415149` bytes
- Median/p95 one-row latency: `0.8684000000000001` / `1.4702` ms
