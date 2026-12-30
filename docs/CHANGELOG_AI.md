# AI platform changelog

## R16 - Recommendation API and exposure log

- Implemented the USER-protected recommendation routes for-me and similar
  using R14/R15, with 1–50 limits and the D01 error envelope.
- Added `RecommendationLog` in ai_db for successful response lists, including
  cache hits and empty results. The log records UUIDs, scores, source, and time.
- Recheck current auction metadata and eligibility before returning shortlists.
- Marked both AI OpenAPI operations implemented and documented the P08 caller
  fallback flow with its 800 ms deadline.

## P05 - Transactional outbox and fraud contract

- Added `contracts/events/fraud.flagged.v1.json` for event
  `fraud.flagged`, schema version 1, producer `ai`.
- The event publishes to durable topic exchange `ai_exchange` with routing key
  `fraud.flagged`; `aggregateId` is `caseId` and the first version is 1.
- Added the `ai_db` `OutboxEvent` migration, transactional enqueue helper,
  confirmed publisher relay, lease/retry/backoff behavior, and readiness
  reporting.
- P07 owns the Notification consumer binding and `FRAUD_ALERT` enum. P05 does
  not add that binding or enum.

## P06 - Docker Compose, `ai_db`, and KrakenD integration

- Added multi-stage `ai-service/Dockerfile` (`base`, `dependencies`, `migration`,
  `runtime`) with `libgomp1` for LightGBM/SHAP, non-root `appuser`, and
  `contracts/events` schema directory support; updated `.dockerignore` for
  Python tooling and offline artifacts.
- Extended `scripts/platform/setup.mjs`, `scripts/platform/env.mjs`,
  `scripts/platform/db-bootstrap.mjs`, and `.env.example` to provision the
  dedicated `ai_app` role and isolated `ai_db` database (without creating a
  Prisma shadow database or altering the 6 existing NestJS databases).
- Added `ai-migrate` and `ai-service` to `docker-compose.yml` (with only
  `.local/keys/public.pem` mounted read-only and no reverse dependencies from
  the 6 NestJS services) and dev port/mount overrides in
  `docker-compose.override.yml`.
- Added `contracts/openapi/ai.json` (`x-service: "ai"`, `x-port: 8000`) with
  the 8 D01 REST operations (`/api/ai/health`, `/api/events`, recommendation,
  and admin fraud case endpoints) and updated `scripts/platform/catalog.mjs`
  (`gatewayServices`/`gatewayDocuments`) so `npm run contracts:generate`
  publishes AI routes to `krakend/krakend.json` while keeping `services`,
  `documents()`, and `libs/common/src/contracts/http.generated.ts` scoped to the
  6 NestJS services.

## F17 - Post-auction fraud scoring and cases

- Added `auction.ended` post-auction scoring after P04 projection updates.
- Added `FraudCase` with unique `(auctionId,bidderId)`, PENDING initial status,
  nullable F18 review fields, and a reference to the originating `FraudScore`.
- Added transactional `fraud.flagged` enqueueing only when a new case is inserted.
- Added runtime-compatible model selection, rules fallback, positive SHAP
  reason selection, bidder-limit configuration, and post-auction score metadata.
- F17 does not lock accounts or add a Notification consumer or `FRAUD_ALERT`
  enum; those remain owned by F18/P07.

## P07 - Notification FRAUD_ALERT consumer and internal Auth admin recipients

- Added internal route `GET /internal/auth/notification/admin-recipients` to
  `contracts/openapi/auth.json` and `apps/auth-service` (`x-auth: "internal"`,
  protected by `INTERNAL_NOTIFICATION_KEY`, excluded from KrakenD), returning
  only `{ userIds }` of active `ADMIN` users without PII.
- Added `FRAUD_ALERT` to `Notification.type` in
  `contracts/openapi/notification.json`, `apps/notification-service/prisma/schema.prisma`,
  and an additive Prisma migration (`ALTER TYPE "NotificationType" ADD VALUE 'FRAUD_ALERT'`).
- Added RabbitMQ binding `['ai_exchange', 'fraud.flagged']` to
  `queue.notification.events` in `libs/common/src/constants/rmq.constant.ts`,
  added `InternalHttp.adminNotificationRecipients` in
  `libs/common/src/platform/internal-http.ts`, and added a pre-transaction
  `prepare` hook with fast-path `ProcessedEvent` dedupe in
  `libs/common/src/platform/messaging.ts` so internal Auth lookups run outside
  the 5s Prisma transaction timeout.
- Implemented `NotificationConsumer` (`prepareFraudFlagged` / `handleFraudFlagged`)
  and `buildNotificationsFromFraudFlagged` to persist `FRAUD_ALERT` records
  with `{ caseId }` metadata inside `tx` and emit Socket.IO `/notifications`
  (plus best-effort email template support when enabled) post-commit.

## P08 - Static recommendation and admin fraud demo with client fallback

- Added standalone static web demo under `ai-service/demo/` (`index.html`,
  `styles.css`, `js/api.js`, `js/fallback.js`, `js/app.js`) served on
  `http://localhost:3000` via `ai-service/app/demo/` (`python -m app.demo`) or
  `python3 -m http.server 3000 --directory ai-service/demo`, calling KrakenD
  without modifying any backend service, contract, or gateway config.
- Implemented USER workflows: "Dành cho bạn" (`GET /api/recommendations/for-me`),
  "Phiên tương tự" (`GET /api/auctions/{id}/similar`), and `view`/`watch`
  event tracking (`POST /api/events` with `Idempotency-Key`), plus an 800 ms
  `AbortController` client fallback to Auction/Product/Bids REST (`ACTIVE`
  `ending_soon` and `PENDING` `starting_soon`, category enrichment via
  `GET /api/products/{id}`, fail-closed `/bids` check, and deterministic
  ranking).
- Implemented ADMIN workflows: fraud stats (`GET /api/admin/fraud/cases/stats`),
  filterable/paginated case table, case inspection and review (`CONFIRMED` /
  `DISMISSED`), and a `FRAUD_ALERT` notifications shortcut panel
  (`GET /api/notifications`).
- Added automated unit tests (`ai-service/demo/tests/fallback.test.js` and
  `ai-service/tests/test_demo.py`) and updated P08 documentation.

## P09 - Isolated integration stack, fixtures, and locked load config

- Added [`ai-service/tests/fixtures/load_config.json`](../ai-service/tests/fixtures/load_config.json)
  locking the D01 isolated stack ports, `PLATFORM_DEMO_ENABLED=false` /
  `AI_CONSUMER_ALLOW_DEMO=false` / `resetVolumes=false` safety flags, load
  parameters (`30` warmup requests, `300` measured requests per route,
  `concurrency=5`), p95 targets (`≤ 500 ms` with error rate reporting for
  `for-me`/`similar`; `≤ 10%` p95 delta for valid bids with AI disabled vs
  enabled), and `results/latency.csv` provenance columns for `T-P02`.
- Added [`ai-service/tests/integration_fixtures.py`](../ai-service/tests/integration_fixtures.py)
  with `IntegrationStackConfig` isolation guards (rejecting personal `.env`,
  non-`verify`/`test` project names, non-`ai_db` URLs, and `-v`/`--volumes`/`reset`
  compose flags), deterministic fixture builders (`seed=42`, schema-validated
  RMQ envelopes, alternating valid bid schedule), and `check-stack` /
  `seed-fixtures` REST helpers.
- Added [`ai-service/tests/test_p09_integration_fixtures.py`](../ai-service/tests/test_p09_integration_fixtures.py)
  covering unit validation and opt-in isolated stack readiness, and documented
  the setup and benchmark runbook in Section 6 of [`docs/demo-runbook.md`](demo-runbook.md).

## T-P01 - Duplicate, rollback, retry, and DLQ reliability verification

- Added unit and real PostgreSQL/RabbitMQ integration tests for `ai-service`
  (`ai-service/tests/test_tp01_reliability.py`,
  `ai-service/tests/test_tp01_reliability_integration.py`) verifying single
  `FraudScore`/`FraudCase`/`OutboxEvent` creation on duplicate events,
  transactional rollback of `ProcessedEvent` on injected faults, retry
  recovery, and DLQ routing/replay.
- Added unit and integration tests for `notification-service`
  (`apps/notification-service/src/notification/consumers/fraud-alert-reliability*.spec.ts`)
  verifying deduplicated `FRAUD_ALERT` delivery, transient Auth retry,
  PostgreSQL rollback, and DLQ routing for invalid/malformed messages.

## T-P02 - E2E gateway/JWT/fraud/recommend, outage fallback, and p95 latency benchmark

- Added E2E and resilience test suites in `ai-service/tests/tp02_latency_runner.py`,
  `ai-service/tests/test_tp02_e2e_and_latency.py`, and
  `ai-service/tests/test_tp02_e2e_integration.py` covering KrakenD/direct
  JWT & RBAC enforcement, `bid -> FraudCase -> FRAUD_ALERT -> admin review`,
  both recommendation routes, 800 ms timeout fallback, and AI outage/recovery.
- Recorded real isolated gateway benchmark results (30 warmup + 300 measured
  requests @ concurrency 5, `seed=42`) in [`results/latency.csv`](../results/latency.csv),
  later hardened and optimized in `66c0295`.

## T-P03 - Platform verification and blocking-issue closure

- Fixed Ruff formatting drift detected on `main` in
  `ai-service/app/recommend/fallback.py` and `ai-service/tests/test_fraud_e5.py`
  (`ca7f725`), restoring `ruff format --check app tests` (`122 files already formatted`).
- Executed full contract, boundary, Prisma schema, 6-service typecheck/build/lint,
  unit, 15-spec backend integration, 11-step Golden Flow E2E, legacy Auth
  migration upgrade, 12-check platform smoke (on isolated `auction-ai-verify`
  with `PLATFORM_DEMO_ENABLED=true`), P08 JS fallback, and `ai-service`
  verification; published results and open non-blocking notes in
  [`results/platform_verification_report.md`](../results/platform_verification_report.md).

## `[F-ML]` Đưa mô hình ML phát hiện gian lận (`fraud-runtime-v2`) vào `ai-service`

- **`ai-service/app/fraud/features.py`:**
  - Thêm schema chuẩn `ML_SCHEMA_VERSION = "fraud-runtime-v2"`, `ML_FEATURE_NAMES` (8 đặc trưng không-null, bỏ `successive_outbidding`), `ML_FEATURE_UNITS`, `ML_FEATURE_SCHEMA`.
  - Thêm `extract_ml_runtime_features` và `to_ml_ordered_vector` dùng chung cho cả pipeline huấn luyện và suy luận runtime (chuẩn hóa `auction_bids`, `auction_starting_price = log1p_vnd`, `early_bidding = progress_ratio_[0,1]`, `auction_duration = hours`).
- **`ai-service/app/simulate/fraud_ml.py`:**
  - Thêm bộ sinh dữ liệu mô phỏng đa kịch bản (shill đơn lẻ nhiều biến thể, shill thích nghi, tập unseen held-out `unseen_stealth_shill`, các kịch bản hợp lệ: phiên sôi động, đặt sát giờ, người mới, người mua trung thành, người thắng nhiều), có ≥ 35 phiên nền mỗi danh mục và chia tập theo nhóm `auction_id`.
- **`ai-service/app/fraud/train_runtime.py`:**
  - Huấn luyện Logistic Regression, Random Forest, LightGBM với `class_weight="balanced"`, chọn ngưỡng trên validation, so sánh với `rules-v1` (kèm precision giả định ở tỷ lệ 1%, 2%, 5%) và xuất kết quả ra `results/fraud_ml_runtime_*.csv` cùng model + model card trong `ai-service/models/`.
- **`ai-service/app/fraud/verify_runtime_model.py`:**
  - Script kiểm tra ≥ 5 ca khớp đặc trưng và tính hợp lệ của `feature_schema` trước khi tự động đặt `runtime_compatible = true` trong model card.
- **`ai-service/app/fraud/realtime.py` & `ai-service/app/fraud/post_auction.py`:**
  - Cập nhật `load_compatible_artifact_with_reason` kiểm tra `feature_schema` (`name`, `order`, `unit`, `schema_version`) và `runtime_compatible = true`, lưu `last_fallback_reason` và `active_scorer`.
  - Khi nạp mô hình `fraud-runtime-v2`, tự động trích xuất vector 8 đặc trưng qua `extract_ml_runtime_features`; mọi lỗi hoặc lệch schema đều fallback an toàn về `rules-v1` kèm log `WARNING`.
- **`ai-service/app/routers/health.py`:**
  - Thêm endpoint `GET /health/fraud` trả về `activeScorer` (`model_id` hoặc `rules-v1`), `mode`, `schemaVersion` và `lastFallbackReason`.
- **Cấu hình & Tài liệu:**
  - Cập nhật `.env.example`, `docker-compose.yml`, `ai-service/models/README.md`.
  - Thêm `docs/FRAUD_ML_STATUS.md`, `docs/FRAUD_ML_ASSUMPTIONS.md`, `docs/FRAUD_FEATURE_ALIGNMENT.md`, `docs/LIMITATIONS.md`.
  - Thêm bộ kiểm thử `ai-service/tests/test_fraud_ml_runtime.py`.
