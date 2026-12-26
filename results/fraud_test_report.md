# Fraud QA independent test report

Date: 2026-12-26

Branch: `test/fraud-qa`

Baseline commit: `dc45a721ba9a7661eec5f1983acc1595e961e037`

Scope: independent QA for fraud detection only. No product code was changed.

## 1. Executive summary

| Category | Result |
| --- | --- |
| Focused fraud unit tests | 87 passed |
| UCI E1-E4 experiment tests | 21 passed |
| Reliability unit tests | 8 passed |
| Notification fraud unit tests | 4 passed |
| Added independent QA tests | 6 passed |
| AI/Notification integration tests | 15 skipped because dedicated integration env/stack was not supplied |
| Contract consistency | Failed: `libs/common/src/contracts/events.generated.ts` drift |
| Python QA-test lint/format | Passed |
| Docker | Available (Docker Desktop 4.99.0, Engine 29.9.3) |

Total executed and passed: **120**.

No test failure was observed in the executed unit suites. The contract check
failed, and integration/stack behavior remains **not verified** rather than
reported as passing.

## 2. Commands and evidence

All commands were run from the repository root unless stated otherwise.

```powershell
Set-Location ai-service
py -3.13 -m pytest tests/test_fraud_features.py tests/test_fraud.py tests/test_fraud_realtime.py tests/test_fraud_post_auction.py tests/test_fraud_routes.py tests/test_fraud_simulator.py tests/test_fraud_e5.py tests/test_fraud_qa.py -q
# 87 passed

py -3.13 -m pytest tests/test_fraud_eda.py tests/test_fraud_train.py tests/test_fraud_compare.py -q
# 21 passed

py -3.13 -m pytest tests/test_tp01_reliability.py -q
# 8 passed

py -3.13 -m pytest -m integration tests/test_fraud_realtime_integration.py tests/test_fraud_post_auction_integration.py tests/test_fraud_routes_integration.py -q
# 3 skipped: set AI_TEST_DATABASE_URL

py -3.13 -m pytest -m integration tests/test_tp01_reliability_integration.py -q
# 4 skipped: set AI_TEST_DATABASE_URL and RABBITMQ_URL

py -3.13 -m pytest -m integration tests/test_tp02_e2e_integration.py -q
# 5 skipped: set AI_INTEGRATION_STACK_READY=true, PLATFORM_TEST_PROJECT, and PLATFORM_ENV_FILE

py -3.13 -m ruff format --check tests/test_fraud_qa.py
py -3.13 -m ruff check tests/test_fraud_qa.py
# passed

Set-Location ..
npm exec vitest run apps/notification-service/src/notification/consumers/fraud-alert-reliability.spec.ts
# 4 passed

npm exec vitest run apps/notification-service/src/notification/consumers/fraud-alert-reliability.integration.spec.ts
# 3 skipped

npm run contracts:check
# failed: Contract drift: libs/common/src/contracts/events.generated.ts

docker version
# Docker client/server available
```

## 3. Requirement-to-test gap matrix

The "before" column describes the existing suite before this QA change. The
"after" column describes the resulting independent QA position.

| Group | Before | Gap | After / status |
| --- | --- | --- | --- |
| A. Features and cutoffs | `test_fraud_features.py` covered hand calculation, 9 features, prefix/history cutoffs, future leakage, ordering, mutation, zero mean, one bid, timezone-aware datetime, UCI normalizer. | Explicit extreme values and strict rule-adjacent numeric cases were weak. | Added independent extreme-value/no-mutation test. **Pass**. |
| B. Scoring modes | `test_fraud.py`, `test_fraud_realtime.py`, `test_fraud_post_auction.py` covered rules, model compatibility, inference fallback, SHAP fallback, reason cap. | Strict just-outside rule threshold and controlled threshold mutation were not explicit. Artifact checksum/clean-process reload were not independently asserted. | Added exact/just-outside threshold, mutation sensitivity, checksum/size, and clean-process load tests. **Pass**. |
| C. Realtime bid.placed | Unit tests covered dedupe, projection, out-of-order, invalid aggregate, JSONB constraints, future exclusion. | Real PostgreSQL/RabbitMQ behavior was not available in this run. | Unit evidence **pass**; integration **not verified**. |
| D. Post-auction | Unit tests covered atomic score/case/outbox, replay idempotency, enqueue failure rollback, below-threshold score. | Real PostgreSQL transaction behavior was not available. | Unit evidence **pass**; integration **not verified**. |
| E. Outbox and fraud.flagged | Unit tests covered outbox enqueue, replay, rollback and reliability helpers. | Broker confirm, lease expiry, parallel relay and real DLQ behavior were not available. | Unit evidence **pass**; real broker behavior **not verified**. |
| F. Notification | Existing Notification reliability unit tests covered dedupe, Auth retry, rollback and malformed messages. | Real broker/PostgreSQL/socket behavior was not available. | 4 unit tests **pass**; 3 integration tests skipped. |
| G. Admin API | Route unit tests covered role matrix, list/detail/stats/PATCH validation and repository outcome mapping. | Real PostgreSQL concurrency and gateway JWT behavior were not available. | Route unit evidence **pass**; PostgreSQL/gateway integration **not verified**. |
| H. Security/privacy | Existing route tests cover role and body-field rejection; normalizer tests cover hostile numeric values. | SQL injection, log redaction, PII retention and gateway role escalation were not directly tested here. | **Partial / not verified**. |
| I. Failure recovery | Reliability unit tests passed; existing retry/DLQ helpers were exercised. | Real RabbitMQ retry/DLQ and AI outage/recovery stack were not available. | 8 unit tests **pass**; 4 reliability integration + 5 TP02 E2E tests skipped. |
| J. UCI/model experiments | EDA/train/compare tests passed; existing experiment tests cover split, provenance and metrics. | The UCI CSV was present, but no independent re-run of the full CLI artifact generation was performed. | 21 tests **pass**; CLI regeneration **not verified**. |
| K. Simulator | Existing simulator tests covered deterministic files, four scenarios, invariants, future leakage and provenance. | No independent load or separate UCI/simulator comparison beyond existing tests. | Simulator tests **pass**. |
| L. Contracts/docs | Existing contract check was run. | Contract drift was found. | **Fail**: generated events contract drift. |

## 4. Added QA tests

The independent test file is
[`ai-service/tests/test_fraud_qa.py`](../ai-service/tests/test_fraud_qa.py).

It adds:

1. Exact rule thresholds and just-outside values.
2. A custom threshold immediately above the rounded two-signal score.
3. Controlled mutation of `TENDENCY_RULE_THRESHOLD` showing score/reason
   sensitivity.
4. Extreme values, `NaN`, `Infinity`, negative values, and input immutability.
5. SHA-256 and size verification for both documented model artifacts.
6. A compatible artifact load in a clean Python process.

## 5. Mutation sensitivity

The QA test mutates `TENDENCY_RULE_THRESHOLD` in memory from `0.80` to `0.81`
and verifies that the same feature vector changes from:

- score `1/3`
- reason `high_seller_concentration`

to:

- score `0`
- no reasons

This confirms the test is sensitive to a changed tendency threshold. No product
file was modified.

## 6. Bugs and discrepancies

### QA-FRAUD-001 — Generated event contract drift

- **Severity:** Medium
- **Owner:** Tuấn
- **Status:** Open
- **Affected:** `libs/common/src/contracts/events.generated.ts`
- **Observed:** `npm run contracts:check` fails with
  `Contract drift: libs/common/src/contracts/events.generated.ts`.
- **Expected:** Generated contract output matches contract sources.
- **Actual:** Contract check reports drift.
- **Reproduction:** Run `npm run contracts:check` at commit
  `dc45a721ba9a7661eec5f1983acc1595e961e037`.
- **Evidence:** Command output captured in this report.
- **Scope note:** No generated file was edited by this QA run.

No product-code defect was established by the executed unit tests.

## 7. Test plan workbook update (Markdown)

| Test case | QA status | Evidence |
| --- | --- | --- |
| TC01 · Fraud features | Pass | `test_fraud_features.py`, `test_fraud_qa.py` |
| TC02 · LR/RF/LGBM and thresholds | Pass | `test_fraud_eda.py`, `test_fraud_train.py`, `test_fraud_compare.py`, `test_fraud.py` |
| TC03 · Fraud simulator/E5 | Pass | `test_fraud_simulator.py`, `test_fraud_e5.py` |
| TC04 · Duplicate delivery | Not verified | Unit dedupe passed; real PostgreSQL/RabbitMQ integration skipped |
| TC05 · Rollback/retry/DLQ | Partial | 8 reliability unit tests passed; 4 real integration tests skipped |
| TC06 · Admin review | Partial | Route unit tests passed; real PostgreSQL/gateway integration skipped |
| TC11 · AI outage/bid fallback | Not verified | 5 TP02 E2E integration tests skipped |

No `Pass` is assigned to a case that was not run.

## 8. Bug log workbook update (Markdown)

| ID | Description | Severity | Owner | Status |
| --- | --- | --- | --- | --- |
| QA-FRAUD-001 | `contracts:check` reports generated event contract drift | Medium | Tuấn | Open |

## 9. Remaining risks and unverified items

- Real PostgreSQL transaction behavior for F15/F17/F18 is not verified in this
  run because `AI_TEST_DATABASE_URL` was not supplied.
- Real RabbitMQ confirm/retry/DLQ, parallel relay, lease expiry and broker
  outage/recovery behavior is not verified.
- Notification socket-after-commit behavior and real Admin recipient lookup
  are not verified.
- Gateway JWT/RBAC, direct-route behavior, and `x-user-id` spoofing are not
  verified against a running isolated stack.
- SQL injection, log redaction and PII retention were not directly exercised.
- The isolated Compose stack was not started because no dedicated
  `PLATFORM_TEST_PROJECT`/`PLATFORM_ENV_FILE` was supplied.
- Full CLI E1-E4 regeneration was not performed; existing test coverage passed.
- Contract drift remains open and blocks a clean `contracts:check`.

## 10. Recommendation before demo/tag

Do not claim full end-to-end fraud verification. The executed unit suites are
healthy, but real PostgreSQL/RabbitMQ/gateway behavior remains unverified.
Before demo or tag:

1. Resolve `QA-FRAUD-001` and rerun `npm run contracts:check`.
2. Start an isolated Compose project with a dedicated integration env.
3. Run the 3 fraud DB integrations, 4 reliability integrations, 5 TP02 E2E
   integrations, and 3 Notification integration tests.
4. Re-run the 120 unit checks after integration fixes.
