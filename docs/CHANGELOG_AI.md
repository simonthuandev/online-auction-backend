# AI platform changelog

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
