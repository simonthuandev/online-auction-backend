# Random Forest fraud model card

- Model version: `rf-3e24ffb-f23a8d4e33c2`
- Experiment: `E2`
- Model: `random_forest`
- Created at commit: `3e24ffbe3ed26068b25439eff3037b86a3778780`
- Created at: `2026-12-20T11:09:54+07:00`
- Config hash: `f23a8d4e33c2`
- Data manifest hash: `f76ed5d0223a7f1a36a80bedcccc2beff080e27fd6873cab0ea74253730600db`
- Artifact SHA-256: `5A8A0C18F6B2A52A44FB5A862C2A6C2D66A3CF59FE9FF1439ACFA9ECDF57AE37`
- Artifact size: `1,019,489` bytes
- Metadata: [`rf-3e24ffb-f23a8d4e33c2.metadata.json`](rf-3e24ffb-f23a8d4e33c2.metadata.json)

## Purpose and scope

This artifact is an offline comparison artifact for the UCI Shill Bidding
dataset. It is **not** validated for direct runtime inference. It can only
support ranking or review assistance; it is not an automatic punishment
decision and it never locks an account.

The current runtime uses `rules-v1` because this artifact declares
`runtime_compatible=false`. A model may be selected only after a separate,
verified runtime compatibility gate.

## Training data and provenance

- Source: UCI Shill Bidding Dataset, UCI dataset ID `562`, CC BY 4.0.
- Source URL: `https://archive.ics.uci.edu/dataset/562/shill+bidding+dataset`.
- Input: `data/uci_shill_bidding.csv`.
- Dataset SHA-256:
  `f76ed5d0223a7f1a36a80bedcccc2beff080e27fd6873cab0ea74253730600db`.
- Rows: `6,321`; columns: `13`; unique auctions: `807`; unique bidders:
  `1,054`.
- Label: `Class`; normal rows: `5,646`; shill rows: `675`; positive rate:
  `0.106787`.
- The three identifiers (`Record_ID`, `Auction_ID`, `Bidder_ID`) and `Class`
  are excluded from `X`. `Auction_ID` is retained only as the `GroupKFold`
  group key.
- No missing values or duplicate record IDs/auction-bidder pairs were recorded
  in the manifest.

This is offline auction data, not this system's production telemetry. It is
not evidence that the model has real-user performance.

## Split and evaluation

- Strategy: 5-fold `GroupKFold` by `Auction_ID`.
- Seed: `42`.
- E1 split fingerprint:
  `dc5a863b410f4546120f485eaa6b74ecb933fb5b3bab3ae6e47f22ca61695fd7`.
- E2 reuses the authoritative E1 fold assignments and verifies row order,
  fold coverage, and no auction overlap between train and validation.
- Preprocessing: fold-local `SimpleImputer(strategy='median')`; the tree
  pipeline does not use a scaler.
- Threshold selection: one threshold from all out-of-fold probabilities,
  selected by maximum F1. The artifact stores `0.58`.
- T-F03 validation threshold: `0.548` (mean of the five inner-validation
  thresholds; pooled threshold `0.548`). The difference from the artifact
  threshold is `-0.032`.

The following fold means are from T-F03. `±` is the standard deviation across
five outer folds.

| Mode | Evaluation | PR-AUC | F1 | Precision | Recall |
| --- | --- | ---: | ---: | ---: | ---: |
| Full UCI | E1 baseline | `0.949929 ± 0.023169` | `0.914037 ± 0.015809` | `0.846737 ± 0.031001` | `0.993772 ± 0.010254` |
| Full UCI | E2 RF | `0.996727 ± 0.003157` | `0.986537 ± 0.005744` | `0.994025 ± 0.006351` | `0.979174 ± 0.006513` |
| Runtime-simulated | E1 baseline | `0.745834 ± 0.012292` | `0.691063 ± 0.022497` | `0.644860 ± 0.015188` | `0.745935 ± 0.048431` |
| Runtime-simulated | E2 RF | `0.763531 ± 0.029087` | `0.708486 ± 0.028635` | `0.639912 ± 0.045145` | `0.795964 ± 0.027910` |

The artifact OOF overall metrics are PR-AUC `0.996924`, ROC-AUC `0.999517`,
precision `0.993985`, recall `0.979259`, and F1 `0.986567` at threshold
`0.58`.

T-F03 concludes that full-mode E2 is better than E1 beyond the reported fold
variability for PR-AUC and F1, while RF and LightGBM are not distinguishable.
In runtime-simulated mode, E1 vs E2 is not distinguishable for PR-AUC or F1.
No stronger claim is made.

## Features

The model uses the nine canonical features in this order:

1. `bidder_tendency`
2. `bidding_ratio`
3. `successive_outbidding`
4. `last_bidding`
5. `auction_bids`
6. `auction_starting_price`
7. `early_bidding`
8. `winning_ratio`
9. `auction_duration`

The runtime formulas are defined in `ai-service/app/fraud/features.py`.
`successive_outbidding` is always `null` in runtime v1 because the Auction
service rejects consecutive bids by the current leader. The runtime-simulated
evaluation sets that feature to null and applies the fold-local median imputer.

The current runtime also differs on four other features:

- `auction_bids`: UCI normalized ratio vs runtime ratio to same-category
  historical peer mean.
- `auction_starting_price`: UCI normalized ratio vs runtime integer VND.
- `early_bidding`: UCI continuous progress vs runtime binary `0/1`.
- `auction_duration`: UCI days vs runtime seconds.

## Explainability

T-F03 verifies `shap_compatible=true`, `shap_stable=true`,
`additivity_ok=true`, and `reason_mapping_valid=true`. It also verifies that
the three identifier columns are absent from the model matrix
(`id_columns_present=false`). The explanation samples use the exact outer-fold
model that scored each held-out row and select up to three positive SHAP
contributions.

The SHAP feature-to-reason mapping is defined in
`ai-service/app/fraud/reasons.py`. This is explanation support for review, not
a causal proof or a basis for automatic punishment.

## Runtime compatibility and fallback

- `runtime_compatible`: `false`.
- `shap_compatible`: `true`.
- Clean-process reload: `true`.
- Current runtime selection: `rules-v1`, not this model.
- Required library versions from the artifact metadata: Python `3.13.6`,
  NumPy `2.2.4`, scikit-learn `1.6.1`, LightGBM `4.6.0`, joblib `1.4.2`,
  SHAP `0.48.0`.
- Reference one-row inference latency: median `12.77585 ms`, p95 `15.4606 ms`.
  This is a reference measurement, not a system load or gateway latency result.

The current runtime rejects this artifact because the feature units and
availability do not match runtime v1. F15/F17 must fail closed to rules when
`runtime_compatible` is false. A future compatible artifact requires a separate
card/schema check, clean-process load, exact feature order, threshold check,
and trusted artifact provenance.

`.joblib` loading is sensitive to library/version differences and executes
serialized Python objects. Load only trusted artifacts from a verified path;
do not load an untrusted file.

## Risks and limitations

- UCI class imbalance and distribution shift can make offline metrics
  optimistic for real auctions.
- Runtime unit/scale differences and missing `successive_outbidding` remain
  unresolved.
- A threshold from UCI cannot be assumed to transfer to production.
- The model may be vulnerable to adaptive behavior and changes in bidder,
  seller, category, and auction timing patterns.
- No real-user calibration, real-user labels, or production latency/load
  measurement is included.

## Evidence

- [`results/fraud_e2.csv`](../../results/fraud_e2.csv)
- [`results/tf03/fraud_e1.csv`](../../results/tf03/fraud_e1.csv)
- [`results/tf03/fraud_e2.csv`](../../results/tf03/fraud_e2.csv)
- [`results/tf03/fraud_e1_e2_e3_comparison.csv`](../../results/tf03/fraud_e1_e2_e3_comparison.csv)
- [`results/tf03/fraud_e4.csv`](../../results/tf03/fraud_e4.csv)
- [`results/tf03/fraud_e4_shap.csv`](../../results/tf03/fraud_e4_shap.csv)
- [`data/uci_shill_bidding.manifest.json`](../../data/uci_shill_bidding.manifest.json)
