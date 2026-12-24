# E5 fraud simulator summary

## Scope and provenance

- Experiment: `E5`, data source: `simulator` only.
- Pipeline: `extract_runtime_features` -> `score_features`, post-auction stage.
- Mode: rules (`rules-v1`) only. The current RF/LGBM metadata declares
  `runtime_compatible=false`, so model mode was rejected rather than simulated.
- Seeds: `42,43,44,45,46`; `history_days=14`, `eval_days=7`.
- Feature mode: runtime, with `successive_outbidding=null`.
- Threshold: `2/3`, from the runtime rule config.
- Commit hash: `1a371446b928687e210813f629935d9d7fffb0f4` (E5 code commit).
- CSV: [fraud_e5.csv](./fraud_e5.csv).
- Pre-fix comparison: [fraud_e5_before_fix.csv](./fraud_e5_before_fix.csv).

## Results after fix

All values are aggregate across five declared seeds. The standard deviation
between seeds is `0` for the reported binary metrics because the seed-specific
data and static rules produce identical decisions.

| Scenario | Recall / detection | FPR | Precision | F1 | PR-AUC |
| --- | ---: | ---: | ---: | ---: | ---: |
| `solo_shill` | 1.0000 | - | 1.0000 | 1.0000 | 1.0000 |
| `colluding_pair` | 1.0000 | - | 1.0000 | 1.0000 | 1.0000 |
| `adaptive_shill` | 0.0000 | - | 0.0000 | 0.0000 | 1.0000 |
| `suspicious_legit` | - | 1.0000 | 0.0000 | 0.0000 | 0.0000 |
| `normal_legit` | - | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| Aggregate | 0.7500 | 0.059322 | 0.7500 | 0.7500 | 0.672945 |

The static rules detect solo and colluding scenarios but miss every adaptive
shill. The suspicious-legit hard negative is flagged at 100% FPR, while normal
legit has 0% FPR. Aggregate precision/F1 are 0.75 and PR-AUC is 0.672945.

Detection is post-auction only. Aggregate flagged-pair latency from the pair's
last bid to `endedAt` is 3466.714 seconds mean and 4794 seconds max. Aggregate
case count is 140, or 0.5714 cases per auction (maximum 2).

## Fix impact

The pre-fix E5 config rounded runtime weights and threshold to `0.333333` /
`0.666667`, unlike runtime defaults `1/3` / `2/3`. The pre-fix run therefore
did not flag suspicious-legit pairs. After aligning the config:

- suspicious-legit FPR changed from `0` to `1`;
- aggregate FPR changed from `0` to `0.059322`;
- aggregate precision/F1 changed from `1` / `0.857143` to `0.75` / `0.75`;
- aggregate PR-AUC changed from `0.797945` to `0.672945`.

This is a configuration/provenance fix, not a threshold tuning decision.

## TC03 / workbook update

| Item | Status | Actual evidence |
| --- | --- | --- |
| TC03 simulator determinism and four scenarios | PASS | Same seed byte-for-byte in existing simulator tests; 5 declared E5 seeds; 4 fraud/legit behavioral scenarios plus normal background |
| E5 rules CSV | COMPLETE | [fraud_e5.csv](./fraud_e5.csv), 5 seeds, before/after fix |
| E5 model CSV | NOT RUN | Current RF/LGBM metadata declares `runtime_compatible=false`; fail-closed rejection is verified |
| Handler equivalence | NOT VERIFIED | Postgres integration test added, but `AI_TEST_DATABASE_URL` was absent |
| UCI E1-E4 handoff | EXISTING | Existing E1-E4 CSVs remain separate; no simulator values are inferred as user performance |

## Limits

- The simulator is designed around the current rules and may overstate
  rule-oriented performance.
- The four behavioral scenarios are not representative of real users.
- Model inference is not run because the available artifacts are incompatible.
- Runtime `successive_outbidding` is always null.
- Only 5 seeds and 7 evaluation days are measured.
- No system latency/load or gateway p95 is measured.
- Admin-label calibration and future real-user validation remain open.
