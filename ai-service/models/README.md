# Fraud model artifacts

This directory contains offline UCI fraud-model artifacts. It is not a
recommendation to use them in production.

## Artifact index

| Model version | Experiment | Artifact | Metadata / card | Runtime compatible | SHAP compatible | Runtime recommendation |
| --- | --- | --- | --- | --- | --- | --- |
| `random_forest-runtime-v2-45de826-s42` | Runtime v2 (8 features) | [`random_forest-runtime-v2-45de826-s42.joblib`](random_forest-runtime-v2-45de826-s42.joblib) | [`card`](random_forest-runtime-v2-45de826-s42.model_card.json) | `true` | `true` | **Active runtime model** (`fraud-runtime-v2` schema) |
| `rf-3e24ffb-f23a8d4e33c2` | E2 Random Forest (UCI) | [`rf-3e24ffb-f23a8d4e33c2.joblib`](rf-3e24ffb-f23a8d4e33c2.joblib) | [`metadata`](rf-3e24ffb-f23a8d4e33c2.metadata.json) / [`card`](rf-3e24ffb-f23a8d4e33c2.model_card.md) | `false` | `true` | Do not use (UCI scale mismatch) |
| `lgbm-3e24ffb-fa619d1d6b9f` | E3 LightGBM (UCI) | [`lgbm-3e24ffb-fa619d1d6b9f.joblib`](lgbm-3e24ffb-fa619d1d6b9f.joblib) | [`metadata`](lgbm-3e24ffb-fa619d1d6b9f.metadata.json) / [`card`](lgbm-3e24ffb-fa619d1d6b9f.model_card.md) | `false` | `true` | Do not use (UCI scale mismatch) |

`random_forest-runtime-v2-45de826-s42` is the active runtime model verified against `fraud-runtime-v2` (`app.fraud.verify_runtime_model`). If the artifact is missing, incompatible, or fails inference, runtime fails closed to `rules-v1`.

## Selection rules

F15/F17 must select a model artifact only when all of the following are true:

1. The metadata/card explicitly sets `runtime_compatible=true`.
2. The feature names and order exactly match the nine canonical runtime
   features.
3. The card and metadata agree on the model version, threshold, and
   library/version requirements.
4. A clean-process reload succeeds and the artifact is from a trusted path.
5. The runtime feature units, missing-value behavior, and threshold transfer
   have been separately verified.

If any check fails, runtime must keep `rules-v1`. SHAP compatibility is
separate: `shap_compatible=true` does not make a model runtime-compatible.

## Integrity checks

Run from the repository root:

```powershell
Get-FileHash -Algorithm SHA256 ai-service/models/rf-3e24ffb-f23a8d4e33c2.joblib
Get-FileHash -Algorithm SHA256 ai-service/models/lgbm-3e24ffb-fa619d1d6b9f.joblib
```

Expected values:

| Artifact | SHA-256 | Size |
| --- | --- | ---: |
| `rf-3e24ffb-f23a8d4e33c2.joblib` | `5A8A0C18F6B2A52A44FB5A862C2A6C2D66A3CF59FE9FF1439ACFA9ECDF57AE37` | `1,019,489` |
| `lgbm-3e24ffb-fa619d1d6b9f.joblib` | `F36238E8570934E39AC338C0663136EBD897BC39DD305A916B29532A107E465D` | `415,149` |

The artifact metadata also records the data manifest hash, config hash,
model version, feature order, threshold, library versions, clean-process
reload, SHAP compatibility, and reference inference latency.

## Safety warning

`.joblib` files execute serialized Python objects. Only load an artifact from
a trusted, integrity-checked path. Do not load a downloaded or unverified
file.
