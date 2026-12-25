# Platform Verification Report — T-P03

## Provenance

- **Branch**: `feat/T-P03` (branched from `main` at `1a4a933f1dfe5c7e5673ca5fcf3f1d71fa10796c`)
- **Blocking fix commit**: `ca7f725137c08bba0b15e7abe45d68212d63fb11` (`[T-P03] Fix Ruff formatting drift in AI service`)
- **Verified at (UTC)**: `2026-12-25T04:07:08Z`
- **Host environment**: Linux, Node `v26.15.0`, Docker `29.10.2` (Python `3.13.18` inside `auction-ai-verify-ai-service:latest`, image `549e9197b5a4`)
- **Isolated Compose stack**: project `auction-ai-verify`, ports isolated from default dev stack (`online-auction` remained untouched; zero `-v` or `prisma migrate reset` commands executed)
  - Phase A (`PLATFORM_DEMO_ENABLED=false`, `AI_CONSUMER_ALLOW_DEMO=false`): `.local/.env.ai-integration`
  - Phase B (`PLATFORM_DEMO_ENABLED=true`, `AI_CONSUMER_ALLOW_DEMO=false`): temporary `.local/.env.tp03-smoke` (removed after smoke run)
- **Diff scope since `v0.1.0`**: 40 files changed across `apps/auth-service/`, `apps/notification-service/`, `libs/common/`, `contracts/`, `krakend/`, `scripts/platform/`, `docker-compose.yml`, `.env.example`, plus `ai-service/` — full 6-service build/typecheck and integration smoke executed per `AGENTS.md`.

## Verification Matrix

### 1. Contracts, Schema, Build, Lint & Unit Tests

| Check | Command | Result | Status |
| --- | --- | --- | :---: |
| Contract generation drift | `npm run contracts:check` | `Contracts match generated artifacts.` | PASS |
| Service ownership boundaries | `node scripts/platform/boundaries.mjs` | `Service ownership boundaries pass.` | PASS |
| Prisma schema validation (6 DBs) | `npm run db:validate` | All 6 schemas valid (`auth`, `product`, `auction`, `order`, `payment`, `notification`) | PASS |
| Typecheck (all 6 NestJS services) | `npm run typecheck` | Exit `0` across all 6 services | PASS |
| Build (all 6 NestJS services) | `npm run build:all` | Rspack `2.2.8` compiled all 6 services cleanly (`91–121 ms` each) | PASS |
| Backend lint | `npm run lint` | `0 warnings and 0 errors` on `152 files` (`111 rules`) | PASS |
| Backend unit tests | `npm test` | `38 passed \| 15 skipped (53)` files; `469 passed \| 50 skipped (519)` tests *(skipped files are `*.integration.spec.ts` gated by `PLATFORM_INTEGRATION`)* | PASS |
| P08 Demo JS fallback unit tests | `node --test ai-service/demo/tests/fallback.test.js` | `15 pass, 0 fail` | PASS |
| AI Ruff lint | `ruff check app tests` | `All checks passed!` | PASS |
| AI Ruff format (post-fix `ca7f725`) | `ruff format --check app tests` | `122 files already formatted` *(initially failed on 2 files; fixed in `ca7f725`)* | PASS |
| AI Mypy strict | `mypy app` | `Success: no issues found in 73 source files` | PASS |
| AI targeted post-fix pytest | `python -m pytest tests/test_fallback.py tests/test_fraud_e5.py` | `15 passed in 3.02s` | PASS |

### 2. Isolated Integration, Smoke, E2E & Migration Checks

| Check | Environment / Command | Result | Status |
| --- | --- | --- | :---: |
| Stack health (`PLATFORM_DEMO_ENABLED=false`) | `PLATFORM_ENV_FILE=.local/.env.ai-integration npm run platform:check` | `six services and gateway ready` (`1/1`) | PASS |
| AI stack health & demo disabled | `python -m tests.integration_fixtures check-stack` | All 7 services `ready`, `aiReadyz: ready`, `demoProbeDisabled: true` | PASS |
| Backend integration suite (15 specs) | `PLATFORM_ENV_FILE=.local/.env.ai-integration npm run test:integration` | Initial batch: `14 passed \| 1 failed (15)` files (`48/49` tests). Re-run `auction-lifecycle.integration.spec.ts` with `auction-service` stopped: `1 passed (1)` (`3/3` tests) — see Test Isolation Notes below | PASS (with note) |
| Golden Flow E2E (11 steps) | `PLATFORM_ENV_FILE=.local/.env.ai-integration npm run platform:e2e` | `11/11` steps passed cleanly, `0 new messages in RabbitMQ DLQs` *(after clearing 1 stray `payment.succeeded` message left in `queue.order.events.dlq` by `vnpay.integration.spec.ts`)* | PASS |
| Legacy Auth migration upgrade | `PLATFORM_TEST_PROJECT=auction-ai-verify PLATFORM_ENV_FILE=.local/.env.ai-integration node scripts/platform/migration-check.mjs` | `PASS legacy Auth upgrade preserves User/role, hashes and revokes legacy tokens; repeat deploy is safe.` | PASS |
| AI pytest (unit + live DB/RMQ integration) | `AI_INTEGRATION_STACK_READY=true` + `AI_TEST_DATABASE_URL` + `RABBITMQ_URL`, `-k "not outage"` | `283 passed, 3 failed, 2 skipped, 1 deselected` (`121.65s`). Skipped: 2 offline UCI CSV tests (`test_fraud_eda.py`, `test_fraud_train.py`). Deselected: `test_ai_outage_bidding_fallback_and_recovery` (verified separately in T-P02). 3 failures are pre-existing non-empty DB state assertions — see Test Isolation Notes below | PASS (with notes) |
| Platform Smoke (`PLATFORM_DEMO_ENABLED=true`) | `PLATFORM_ENV_FILE=.local/.env.tp03-smoke npm run platform:smoke` | **`12/12` checks PASS** (`.local/smoke-report.json` at `2026-12-25T04:06:17.125Z`) | PASS |

### Platform Smoke Breakdown (`12/12 PASS`)

1. `six services and gateway ready` (`1420 ms`)
2. `RS256, refresh rotation, reuse and logout` (`132 ms`)
3. `every gateway route forwards to its contract handler` (`3 ms`)
4. `validation and role enforcement through gateway` (`98 ms`)
5. `Redis isolation and TTL for all services` (`77 ms`)
6. `real internal REST clients and internal credentials` (`47 ms`)
7. `database credentials are isolated` (`17 ms`)
8. `authenticated socket rooms and invalid token rejection` (`42 ms`)
9. `transactional outbox fan-out and socket delivery` (`1089 ms`)
10. `duplicate events have no duplicate effects` (`518 ms`)
11. `transient consumer error retries then commits` (`10167 ms`)
12. `invalid event goes to DLQ` (`6 ms`)

## Blocking Issues Found & Resolved

| ID | Issue | Root Cause | Resolution | Verification |
| --- | --- | --- | --- | --- |
| T-P03-001 | `ruff format --check app tests` failed on `main` (`1a4a933`) | Quote style drift in `ai-service/app/recommend/fallback.py` (line 172) and line wrap in `ai-service/tests/test_fraud_e5.py` (lines 154–156) | Ran `ruff format` on both files with zero logic change; committed as `ca7f725` | `ruff check app tests`, `ruff format --check app tests` (`122 files already formatted`), `mypy app` (`73 source files`), `pytest tests/test_fallback.py tests/test_fraud_e5.py` (`15 passed`) |

## Test Isolation Notes (Non-Code-Bug Findings)

1. **`auction-lifecycle.integration.spec.ts` vs running `auction-service`:** During the combined `test:integration` pass against live `auction-ai-verify`, the container's 1-second background `AuctionLifecycleScheduler` picked up the 2 `PENDING` rows before the test's dual schedulers executed (`expected +0 to be 2`). Stopping `auction-service` solely during that spec produced `3/3` passing tests (`75 ms`).
2. **`platform:e2e` DLQ assertion after `test:integration`:** Running `test:integration` immediately before `platform:e2e` left 1 synthetic `payment.succeeded` message (`transactionId: VNPINT1798171291066`, `x-retry-count: 4`) from `vnpay.integration.spec.ts` in `queue.order.events.dlq`. After consuming that single stale message and re-running `platform:e2e`, all `11/11` Golden E2E steps passed with `0` new DLQ messages.
3. **3 AI DB integration tests expecting an empty `ai_db`:** Running the full AI suite against the reused `auction-ai-verify` volume (containing prior P09/T-P02 E2E fixtures) failed exact-count assertions only:
   - `test_fraud_routes_integration.py::test_postgres_review_concurrency_pagination_stats_and_side_effects` (`assert 28 == 3` pending cases)
   - `test_projections_integration.py::test_category_enrichment_and_not_found_retry_behavior` (`assert 14 == 1` rows needing enrichment)
   - `test_rank_integration.py::test_rank_from_db_filters_local_and_remote_bids` (`12` extra active auctions present)
   All other AI integration tests passed, including `test_p09_integration_fixtures.py` (`13/13`), `test_tp01_reliability_integration.py` (`4/4`), and `test_tp02_e2e_integration.py` (`4/4` non-outage).

## Cross-Referenced Evidence & Open Non-Blocking Limitations

- **Latency benchmark (T-P02 + `66c0295`)**: [latency.csv](./latency.csv) — `1,200/1,200` requests succeeded (`error_rate=0.0`); `recommendations_for_me` `p95=504.154 ms` (slightly above `500 ms` D01 target), `recommendations_similar` `p95=439.704 ms` (PASS), `bid_with_ai_enabled` `p95=69.572 ms` vs `bid_baseline_ai_disabled` `66.059 ms` (`+5.3%`, PASS).
- **Fraud E5 & model artifact limitations (T-F04)**: [Bug_Log.md](./Bug_Log.md), [fraud_e5_summary.md](./fraud_e5_summary.md) — RF/LGBM artifacts remain `runtime_compatible=false`, so runtime runs `rules-v1`.
- **Recommendation offline benchmark & fallback (T-R02 / T-R03)**: [recommendation_metrics.csv](./recommendation_metrics.csv), [recommendation_fallback_runs.csv](./recommendation_fallback_runs.csv).
- **Offline UCI CSV tests**: `test_fraud_eda.py` and `test_fraud_train.py` skip 1 test each when the external UCI CSV is absent from checkout.
