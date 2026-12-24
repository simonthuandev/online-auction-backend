# AI Service

FastAPI service for the AI platform. P02 provides liveness/readiness, shared
access-token verification, and the Alembic migration runner. P03 adds the
RabbitMQ consumer inbox. P04 adds the auction/bid read projection, REST
bootstrap, and category enrichment. P05 adds the transactional outbox relay,
R12/R13 add recommendation vectors and interactions, and F15 adds realtime
fraud scoring.

R14 provides `app.recommend.rank.rank_from_db(session, user_id, auction_client,
now=..., weights=..., limit=...)` for an authenticated user's UUID. It ranks
eligible Auction projections with content (TF-IDF vectors and interaction
history), user-based collaborative filtering, recent popularity, urgency, and
price fit. Component scores and the final score are in [0, 1]. Default weights
are 0.35/0.25/0.15/0.15/0.10 respectively; these are initial configuration,
not measured optimal values. `Weights` accepts other nonnegative values that
sum to one for validation experiments. R14 returns internal `RankedAuction`
objects; R15 adds cold-start/fallback/cache and R16 exposes HTTP.

Candidates are `ACTIVE` with `endTime > now` or `PENDING` starting within the
next 24 hours. The scorer rejects the user's own auctions and known bids.
Because a partial local bid projection cannot prove that a user has never bid,
`rank_from_db` checks Auction REST bid pages in batches of up to eight concurrent
requests and discards candidates when pagination or bidder identities cannot be
verified. Category and price preferences are recalculated from R13 interactions
and the latest projection metadata at the ranking time without changing stored
profiles. API latency must still be measured at the R16 performance gate.
Offline validation must pass time-cutoff snapshots for
candidates, vectors and signals, and reserve the test split for final reporting.

### R15 cold-start, fallback and cache

Use one `RecommendationService(auction_client, product_client, cache)` per
AI process. R16 calls `await service.for_me(session, user_id, now=now,
limit=10)` or `await service.similar(session, user_id, source_auction_id,
now=now, limit=10)` with the authenticated UUID, UTC time, and an ai_db
session. Results contain immutable items (`auction_id`, `score`) and a
`source` (`hybrid`, `cold_start`, `content`, or `fallback`). Limits are 1–50.

- Cold-start orders eligible auctions by R13's time-decayed popularity.
- Hybrid and content rankings with a top score below 0.15, or insufficient
  personalization signals, use fallback. Fallback prioritizes matching
  category, earliest end time, and UUID, in that order. Auction REST searches
  ACTIVE and PENDING separately, including unfiltered pages for old auctions.
  Missing category IDs are resolved through Product REST when a category is
  known. A failed Product lookup leaves the category unknown.
- `RecommendationCache(ttl_seconds=60, max_entries=1024)` uses a monotonic
  clock and LRU eviction. Keys include user UUID, mode, source auction and
  limit. Cache hits recheck live Auction detail and bid history before reuse;
  stale or uncertain results are discarded and recalculated. Empty responses
  are recomputed on the next request. Cache lifetime is process-local.
- The existing R14 bid verification is reused, with up to eight concurrent
  candidate checks. Auction source errors exclude unverifiable candidates.
  Similar source lookup errors propagate to R16 for 404/503 mapping.

Tests: `python -m pytest tests/test_fallback.py tests/test_recommend_cache.py`.
Set `AI_TEST_DATABASE_URL` to an isolated `ai_db` for
`python -m pytest tests/test_fallback_integration.py`, which uses real PostgreSQL
and simulated Auction/Product HTTP responses.

### R16 recommendation HTTP API and log

Both routes are protected by the shared RS256 USER access-token dependency.
The caller sends `Authorization: Bearer <accessToken>`. The authenticated JWT
`sub` is the user UUID. The same checks apply through KrakenD and on port 8000.

| Method and route | `source` values |
| --- | --- |
| `GET /api/recommendations/for-me?limit=10` | `hybrid`, `cold_start`, `fallback` |
| `GET /api/auctions/{id}/similar?limit=10` | `content`, `fallback` |

`limit` defaults to 10 and must be an integer from 1 through 50. Example
response shape (illustrative):

```json
{"items":[{"auctionId":"00000000-0000-4000-8000-000000000001","score":0.8}],"source":"hybrid"}
```

An empty `items` array is valid. Invalid parameters produce 400. Missing or
invalid access tokens produce 401. Roles other than USER produce 403. Similar
returns 404 for a confirmed missing source and 503 when source metadata cannot
be fetched or parsed. Error bodies use the existing `code/message/requestId`
envelope. Hybrid/content use the R15 confidence threshold of 0.15. Before
returning a new or cached list the service checks bid history and fresh Auction
detail for the shortlisted items and reevaluates their time eligibility after
the upstream calls.

Run `python -m app.migrate upgrade` to create `RecommendationLog` (migration
`0009_recommendation_log`). Each successful call, including cache hits and
empty results, writes one row with request UUID, user UUID, route kind,
optional source auction UUID, requested limit, recommendation source, ordered
returned auction IDs and scores, and timestamp. The record commits before the
200 response. Failed requests do not write successful-exposure records. The
record contains identifiers and ranking information only.

#### P08 caller fallback guide

1. Call AI through KrakenD with the USER access token and an 800 ms request
   deadline (for example, an `AbortController` in the demo). Accept successful
   response lists, including empty lists, and use `source` to describe them.
2. On AI timeout, network error or non-success response other than an auth or
   invalid-input error, obtain eligible auctions from the public Auction REST
   API. For similar, first confirm the source exists. Preserve a confirmed 404.
3. Request `GET /api/auctions?status=ACTIVE&sort=ending_soon` and
   `GET /api/auctions?status=PENDING&sort=starting_soon` separately, following
   pagination. If the desired category is known, request it with `categoryId`
   and supplement with unfiltered pages to include old auctions. For null
   category IDs, use `GET /api/products/{productId}` to identify the category.
4. Keep ACTIVE auctions whose end time is in the future and PENDING auctions
   starting strictly after now within 24 hours. Exclude the authenticated
   user's own auctions, the similar source, and auctions for which the user has
   already bid (verify `GET /api/auctions/{id}/bids` across pages). Discard
   candidates with unknown eligibility or unconfirmed bid history.
5. Deduplicate by auction UUID and prioritize a matching category, earliest
   end time, then UUID. Return at most the requested limit and label the local
   result `fallback`. If upstream data is unavailable, show an empty list.
   Bidding continues via its own existing request flow.

The caller should propagate 401/403 for login/permission handling and 400 for
input errors. The 800 ms deadline is a client-side fallback budget. Actual
gateway latency is measured separately in the performance task.

#### Static recommendation & admin demo (P08)

`ai-service/demo/` provides a standalone static HTML/CSS/Vanilla ES Module web
app aligned with the P08 caller fallback guide above:

- Serve locally via `cd ai-service && python3 -m app.demo --port 3000` (or
  `python3 -m http.server 3000 --directory ai-service/demo`), talking only to the
  KrakenD gateway (`http://localhost:8080` by default).
- **USER tab:** "Dành cho bạn" (`/api/recommendations/for-me`), "Phiên tương tự"
  (`/api/auctions/{id}/similar`), "Gửi `view` / `watch`" (`POST /api/events`),
  and an optional outage simulator that triggers the 800 ms Auction/Product/Bids
  REST fallback.
- **ADMIN tab:** Fraud summary stats, filtered/paginated case table,
  `FRAUD_ALERT` notification shortcut panel (`GET /api/notifications`), and
  case detail review (`CONFIRMED` / `DISMISSED`).
- Verify with `node --test ai-service/demo/tests/fallback.test.js` and
  `python -m pytest tests/test_demo.py`. See [demo/README.md](demo/README.md).

Run `python -m pytest tests/test_recommend_routes.py` for direct JWT/parameter
checks. With `AI_TEST_DATABASE_URL` set to an isolated ai_db,
`python -m pytest tests/test_recommend_routes_integration.py` checks actual
R15 orchestration and the persisted log through HTTP with simulated upstream
Auction/Product services.

R13 collects authenticated `view` and `watch` events through `POST /api/events`.
Send `{auctionId,type,occurredAt}` with a USER access token and an
`Idempotency-Key` header (1–128 characters). The response is
`202 {"eventId":"<uuid>","status":"accepted"}`. Reusing the key with the
same normalized body returns the same response; a changed body returns 409.
Events more than five minutes in the future return 400. `bid.placed` and
`auction.ended` provide `bid` and `won` through the existing broker consumer.
After migration `0005_interactions`, `Interaction`, `InteractionRequest`, and
`UserProfile` live only in `ai_db`. `rebuild_profile(session, user_id, as_of)`
recalculates category scores and weighted mean prices, including newly enriched
auction metadata. Scores use view=1, watch=2, bid=3, won=5 and a 14-day half-life.

## Requirements and local setup

- Python 3.13 (pinned by `.python-version`).
- PostgreSQL database `ai_db` and a dedicated database role. P06 owns creating
  both in the Compose stack; no database or role is created by this service.
- The Auth public key file and shared JWT settings. The private key must remain
  mounted only by Auth and must never be copied into this service.

From `ai-service/`, create a virtual environment and install the pinned
dependencies:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

For macOS/Linux, use `python3.13 -m venv .venv` and
`source .venv/bin/activate` instead.

Set the environment variables listed below in the process environment. The
root `.env.example` contains only an illustrative AI-service section; replace
the database URL with the local `ai_db` credentials and use the existing
`JWT_PUBLIC_KEY_PATH`, `JWT_ISSUER`, and `JWT_AUDIENCE` values. No real secret
or private key belongs in this repository.

| Variable | Required | Default / purpose |
| --- | --- | --- |
| `AI_SERVICE_NAME` | No | `ai-service` |
| `AI_SERVICE_VERSION` | No | `0.1.0` |
| `AI_ENVIRONMENT` | No | `development`; allowed values are development, test, production |
| `AI_DATABASE_URL` | Yes | PostgreSQL URL using the dedicated role and database `ai_db` |
| `JWT_PUBLIC_KEY_PATH` | Yes | Path to Auth's public PEM key; no private key is read or mounted here |
| `JWT_ISSUER` | Yes | Must match Auth (`online-auction` in the current platform) |
| `JWT_AUDIENCE` | Yes | Must match Auth (`online-auction-api` in the current platform) |
| `AI_LOG_LEVEL` | No | `INFO` |
| `AI_PORT` | No | `8000` |
| `AI_DB_CONNECT_TIMEOUT_SECONDS` | No | `2`; bounded PostgreSQL connection timeout |
| `AI_TEST_DATABASE_URL` | Integration only | Dedicated `ai_db` URL used only by the opt-in migration test |
| `RABBITMQ_URL` | No | Explicit AMQP URL; if empty, it is built from `RABBITMQ_USER`, `RABBITMQ_PASSWORD`, `RABBITMQ_HOST`, and `RABBITMQ_PORT` |
| `RABBITMQ_USER` | No | `auction` |
| `RABBITMQ_PASSWORD` | No | Empty in the example; replace with the local secret |
| `RABBITMQ_HOST` | No | `localhost` |
| `RABBITMQ_PORT` | No | `5672` |
| `AI_CONSUMER_ENABLED` | No | `true`; set `false` to keep HTTP running without consuming |
| `AI_CONSUMER_ALLOW_DEMO` | No | `true` in development/test, `false` in production unless explicitly overridden |
| `AI_CONSUMER_QUEUE` | No | `queue.ai.events` |
| `AI_CONSUMER_EXCHANGE` | No | `auction_exchange` |
| `AI_CONSUMER_ROUTING_KEYS` | No | Comma-separated `auction.started,bid.placed,auction.ended`; `payment.succeeded` is intentionally unsupported |
| `AI_CONSUMER_PREFETCH` | No | `10` |
| `AI_CONSUMER_RETRY_COUNT` | No | `3` retries after the original delivery |
| `AI_CONSUMER_RETRY_TTL_MS` | No | `5000` |
| `AI_EVENT_SCHEMA_DIR` | No | Repository `contracts/events` directory |
| `AUCTION_SERVICE_URL` | No | `http://auction-service:3003`; direct Auction service, not KrakenD |
| `PRODUCT_SERVICE_URL` | No | `http://product-service:3002`; direct Product service, not KrakenD |
| `AI_AUCTION_PAGE_SIZE` | No | `100`; Auction contract maximum |
| `AI_SOURCE_TIMEOUT_SECONDS` | No | `3`; per HTTP request timeout |
| `AI_SOURCE_RETRY_COUNT` | No | `2`; retries after the first request |
| `AI_SOURCE_RETRY_BACKOFF_SECONDS` | No | `1`; exponential retry backoff base |
| `AI_CATEGORY_CACHE_TTL_SECONDS` | No | `60`; product category cache TTL |
| `AI_BOOTSTRAP_ENABLED` | No | `true`; run Auction REST bootstrap |
| `AI_BOOTSTRAP_INTERVAL_SECONDS` | No | `300`; normal bootstrap interval |
| `AI_BOOTSTRAP_RETRY_BACKOFF_SECONDS` | No | `5`; retry interval after bootstrap failure |
| `AI_ENRICHMENT_ENABLED` | No | `true`; run category enrichment |
| `AI_ENRICHMENT_INTERVAL_SECONDS` | No | `30`; category scan interval |
| `AI_ENRICHMENT_RETRY_BACKOFF_SECONDS` | No | `5`; retry interval after worker failure |
| `AI_ENRICHMENT_MAX_PER_CYCLE` | No | `20`; maximum rows enriched per cycle |
| `AI_OUTBOX_ENABLED` | No | `true`; enable the transactional outbox relay |
| `AI_OUTBOX_POLL_INTERVAL_SECONDS` | No | `1`; relay poll interval |
| `AI_OUTBOX_BATCH_SIZE` | No | `10`; rows leased per poll |
| `AI_OUTBOX_LEASE_SECONDS` | No | `15`; lease duration |
| `AI_OUTBOX_BACKOFF_MIN_SECONDS` | No | `1`; initial retry backoff |
| `AI_OUTBOX_BACKOFF_MAX_SECONDS` | No | `60`; retry backoff ceiling |
| `AI_OUTBOX_LEASE_OWNER` | No | Empty; defaults to hostname plus PID |
| `AI_FRAUD_MODEL_PATH` | No | Optional path to a runtime-compatible `.joblib` fraud classifier |
| `AI_FRAUD_MODEL_CARD_PATH` | No | Optional path to the model card JSON paired with `AI_FRAUD_MODEL_PATH` |
| `AI_FRAUD_POST_AUCTION_ENABLED` | No | `true`; enable `auction.ended` scoring |
| `AI_FRAUD_POST_AUCTION_MAX_BIDDERS` | No | `100`; highest-bid-count bidders are selected first |
| `AI_FRAUD_SHAP_TIMEOUT_SECONDS` | No | `5`; per-bidder explanation CPU timeout |
| `AI_FRAUD_RULE_THRESHOLD` | No | `0.666667`; weighted rule threshold |
| `AI_FRAUD_RULE_WEIGHT_TENDENCY` | No | `0.333333`; tendency rule weight |
| `AI_FRAUD_RULE_WEIGHT_BIDDING_RATIO` | No | `0.333333`; bidding-ratio rule weight |
| `AI_FRAUD_RULE_WEIGHT_WINNING_RATIO` | No | `0.333334`; winning-ratio rule weight |
| `AI_FRAUD_MODEL_THRESHOLD_OVERRIDE` | No | Optional model threshold override; metadata threshold is otherwise used |

## Docker Compose & KrakenD integration (P06)

From the repository root:

```bash
npm run setup:dev
docker compose up -d --build
```

- `npm run setup:dev` generates `AI_DB_USER` (`ai_app`), `AI_DB_PASSWORD`,
  `AI_DATABASE_URL` (`postgresql+psycopg://...`), and default `AI_*` settings in
  `.env` while preserving existing secrets and database volumes.
- `db-bootstrap` provisions the isolated `ai_app` PostgreSQL role and `ai_db`
  database (`REVOKE CONNECT FROM PUBLIC`), without touching the 6 NestJS
  databases.
- `ai-migrate` runs `python -m app.migrate upgrade` before `ai-service` starts.
- `ai-service` mounts only `.local/keys/public.pem` read-only and exposes port
  `127.0.0.1:${AI_PORT:-8000}:8000` in dev (`docker-compose.override.yml`).
- `contracts/openapi/ai.json` is the OpenAPI source of truth for KrakenD
  routing (`npm run contracts:generate` / `npm run contracts:check`).

| Method & Path | Backend Path | Auth / Role | Status |
| --- | --- | --- | --- |
| `GET /api/ai/health` | `/readyz` | public | implemented |
| `POST /api/events` | `/api/events` | bearer `USER` | implemented |
| `GET /api/recommendations/for-me` | `/api/recommendations/for-me` | bearer `USER` | implemented |
| `GET /api/auctions/{id}/similar` | `/api/auctions/{id}/similar` | bearer `USER` | implemented |
| `GET /api/admin/fraud/cases` | `/api/admin/fraud/cases` | bearer `ADMIN` | implemented |
| `GET /api/admin/fraud/cases/stats` | `/api/admin/fraud/cases/stats` | bearer `ADMIN` | implemented |
| `GET /api/admin/fraud/cases/{id}` | `/api/admin/fraud/cases/{id}` | bearer `ADMIN` | implemented |
| `PATCH /api/admin/fraud/cases/{id}` | `/api/admin/fraud/cases/{id}` | bearer `ADMIN` | implemented |

Verify direct AI JWT/role enforcement and KrakenD routing:

```bash
curl -s http://localhost:8000/readyz
curl -s http://localhost:8080/api/ai/health
curl -i -X POST http://localhost:8000/api/events -H "x-user-id: 10000000-0000-4000-8000-000000000003"
```

## Run

From `ai-service/`:

```powershell
$env:JWT_PUBLIC_KEY_PATH = (Resolve-Path "../.local/keys/public.pem").Path
python -m app
```

This binds to `0.0.0.0:$AI_PORT` (default `8000`). Settings and the public key
path are validated at startup; missing or invalid required configuration stops
startup with the affected variable names, without printing their values.

Endpoints:

| Route | Behavior |
| --- | --- |
| `GET /healthz` | Fast liveness response; does not access the database. |
| `GET /readyz` | Requires a reachable `ai_db` and all Alembic revisions applied; otherwise returns 503. If the database is ready but the RabbitMQ consumer, outbox relay, or bootstrap is unavailable, returns 200 with `status: degraded` and dependency details. |

Both routes are public. A not-ready response uses the platform envelope:
`{ "code", "message", "requestId", "details"? }`. Valid `X-Request-Id` values are
propagated; otherwise the service creates a UUID. The readiness check does not
include connection strings, SQL, or exception messages in its HTTP response or
logs. The consumer is a background task started in the FastAPI lifespan. It does not
block HTTP startup. Broker loss does not stop the app; the task reconnects and
reasserts topology. Graceful shutdown cancels consumption, waits for active
messages, and closes the broker connection.

## RabbitMQ consumer

D01 confirms the queue and binding below:

```text
auction_exchange (topic)
  auction.started -> queue.ai.events
  bid.placed     -> queue.ai.events
  auction.ended  -> queue.ai.events

queue.ai.events
  -> queue.ai.events.retry (TTL 5000 ms, dead-letter to queue.ai.events)
  -> queue.ai.events.dlq
```

The consumer declares the exchange, main queue, retry queue, DLQ, and bindings
again on startup and reconnect. Queue declarations are durable and idempotent;
conflicting existing queue arguments fail clearly rather than deleting or
changing the queue. The exchange is platform-owned and is never deleted.

The main queue uses manual ACK and prefetch 10. Messages are persistent.
Transient handler errors are copied to the retry queue with `x-retry-count`;
the original is ACKed only after the copy is confirmed. The original delivery
is retried three times after the first attempt, then copied to the DLQ.
Permanent errors (`PermanentMessageError`, unsupported event/schema, invalid
payload, demo disabled in production) go directly to the DLQ. Malformed JSON
is copied to the DLQ as `{ "malformed": "<raw UTF-8 bytes>" }`.

The consumer uses `aio-pika==9.5.5` with publisher confirms. The database
handler runs through an async SQLAlchemy session, so the event loop is not
blocked by synchronous database calls.

## Transactional outbox and relay (P05)

`OutboxEvent` is owned by `ai_db`. Business handlers must use the supplied
async SQLAlchemy session and call `enqueue_event(session, event)` in the same
transaction as their score/case write. The helper validates the event against
`contracts/events`, allocates the next aggregate version under a PostgreSQL
transaction advisory lock, and inserts the durable envelope. It never publishes
after commit.

F17 can build and enqueue a fraud alert with:

```python
event = build_fraud_flagged_event(
    case_id=case_id,
    auction_id=auction_id,
    bidder_id=bidder_id,
    score=score,
    reasons=reasons,
    model_version="rules-v1",
    flagged_at=flagged_at,
    correlation_id=correlation_id,
)
await enqueue_event(session, event)
```

The relay is a background task in the FastAPI lifespan. It leases due rows with
`SELECT ... FOR UPDATE SKIP LOCKED`, preserves aggregate version order, asserts
the durable topic exchange `ai_exchange`, and waits for publisher confirms.
Successful rows become `SENT`; publish errors increment attempts, sanitize the
error, clear the lease, and apply capped exponential backoff. A crash after
publish and before the database update is safe because the same `eventId` is
published again.

Broker loss does not stop HTTP or business writes. `/readyz` reports
`dependencies.broker` and `dependencies.relay` as degraded until the relay
reconnects. The relay is not a notification consumer and does not add P07's
Notification queue binding or `FRAUD_ALERT` enum.

### Inbox transaction

`ProcessedEvent` is a service-owned table with composite primary key
`("consumerName", "eventId")` and `processedAt`. Each delivery starts one
transaction:

1. `INSERT ... ON CONFLICT DO NOTHING` into `ProcessedEvent`.
2. If the row already exists, commit and ACK without calling the handler.
3. If the row is new, call the registered handler in the same transaction.
4. Commit, then run an optional post-commit callback, then ACK.

Handler exceptions roll back both `ProcessedEvent` and business writes. A
crash after commit and before ACK is safe because the replayed event is blocked
by the inbox. Callback failures are logged only; they cannot undo the commit.

### Register handlers

P04/F15/F17/R13 can register an async handler in `app/main.py`:

```python
registry.register("bid.placed", handler)

async def handler(session, event):
    # Use the supplied session for all writes.
    return None
```

The handler signature is `handler(session, event) -> Optional[callback]`.
The callback is run after commit and may be synchronous or asynchronous.
Handlers that are not registered are permanent errors and go to the DLQ.

P04 registers projection handlers for `auction.started`, `bid.placed`, and
`auction.ended`. The registry keeps handlers in registration order. Projection
runs first, so F15/F17 can append fraud handlers later in the same transaction.
The dispatch callback combines callbacks from all handlers and runs them after
commit.

### P04 projection flow

The migration creates `AuctionProjection` and `BidProjection` in `ai_db`.
`AuctionProjection` stores the fields used by fraud/recommendation:
`auctionId`, `productId`, nullable `sellerId/categoryId`, status, start/end
time, starting/current/bid-increment price, currency, leading/winner/final
price, actual `endedAt`, aggregate version, and enrichment metadata.
`BidProjection` stores `bidId`, auction/bidder ID, amount, bid time and
aggregate version.

The event schemas are authoritative:

- `auction.started`: `auctionId`, `productId`, `sellerId`, `startTime`,
  `endTime`. P04 maps it to status `ACTIVE`.
- `bid.placed`: `auctionId`, `productId`, `newBidderId`, `currentPrice`,
  `bidTime`. The event has no `bidId`, so P04 uses `eventId` as `bidId`.
- `auction.ended`: `auctionId`, `productId`, `sellerId`, `winnerId`,
  `finalPrice`, `endedAt`. A null winner/final price is valid.

Every handler uses the supplied async session and performs no HTTP call.
`aggregateVersion` is the projection guard. A version less than or equal to
`lastAggregateVersion` is ignored and is not an error or DLQ. The bid primary
key is `bidId`; a partial unique index on `(auctionId, aggregateVersion)` also
rejects two event bids at the same aggregate version. REST bid rows use
`aggregateVersion=0`, so they do not participate in that partial index.

Out-of-order events are safe. A `bid.placed` or `auction.ended` that arrives
before `auction.started` creates a minimal row from fields present in the
event, with `needsEnrichment=true`. A late `auction.started` cannot move an
`ENDED` row back to `ACTIVE`. Invalid UUIDs raise `PermanentMessageError`,
which goes to the DLQ. Database errors are raised so the transaction rolls back
both `ProcessedEvent` and projection writes.

### Auction REST bootstrap

At startup P04 starts a background bootstrap task. It calls the direct Auction
service routes (`GET /auctions` and `GET /auctions/{id}/bids`) using the
contract query parameters:

- `PENDING`: `status=PENDING&sort=starting_soon`
- `ACTIVE`: `status=ACTIVE&sort=ending_soon`
- pagination: `page`, `pageSize`, with the configured maximum 100

Both status lists are traversed to the contract `total`. The route history
exists and is public, so bootstrap loads it for every open auction. REST bid
rows are idempotent by the REST bid `id`; event bid rows use event ID.

REST snapshots only overwrite a row when `version >= lastAggregateVersion`.
An older snapshot is ignored. Re-running bootstrap is idempotent. Bootstrap
failure is logged, retried with backoff, and exposed by `/readyz` as
`bootstrap: degraded` without blocking HTTP or the consumer.

The maintenance object can be invoked manually through
`application.state.projection_maintenance.run_bootstrap_once()`; the same
object also schedules the enrichment scan.

### Category enrichment

An event/REST snapshot with `categoryId=null` leaves `needsEnrichment=true`.
The background worker scans these rows outside the consumer transaction,
calls direct `GET /products/{productId}` on the Product service, and writes
`categoryId` plus `enrichedAt` in a separate transaction. The Product contract
is public, so P04 sends no internal key or user JWT. It reads `categoryId`,
falling back to `category.id` when present.

The worker uses a small per-product TTL cache and a per-cycle row limit.
Product `404`, timeout, and other REST failures are logged and retried later;
they do not make event handling fail or enter the DLQ. The projection remains
usable with `categoryId=null`.

The current event contracts do not contain `categoryId`, and there is no
cancelled-auction event. P04 therefore cannot infer category from events and
does not create cancellation projection state from a missing event. These
limits remain for F15/F17/R13/P08.

### Docker Compose & KrakenD integration (P06)

From the repository root:

```bash
npm run setup:dev
docker compose up -d --build
```

- `npm run setup:dev` generates `AI_DB_USER` (`ai_app`), `AI_DB_PASSWORD`,
  `AI_DATABASE_URL` (`postgresql+psycopg://...`), and default `AI_*` settings in
  `.env` while preserving existing secrets and database volumes.
- `db-bootstrap` provisions the isolated `ai_app` PostgreSQL role and `ai_db`
  database (`REVOKE CONNECT FROM PUBLIC`), without touching the 6 NestJS
  databases.
- `ai-migrate` runs `python -m app.migrate upgrade` before `ai-service` starts.
- `ai-service` mounts only `.local/keys/public.pem` read-only and exposes port
  `127.0.0.1:${AI_PORT:-8000}:8000` in dev (`docker-compose.override.yml`).
- `contracts/openapi/ai.json` is the OpenAPI source of truth for KrakenD
  routing (`npm run contracts:generate` / `npm run contracts:check`).

| Method & Path | Backend Path | Auth / Role | Status |
| --- | --- | --- | --- |
| `GET /api/ai/health` | `/readyz` | public | implemented |
| `POST /api/events` | `/api/events` | bearer `USER` | implemented |
| `GET /api/recommendations/for-me` | `/api/recommendations/for-me` | bearer `USER` | implemented |
| `GET /api/auctions/{id}/similar` | `/api/auctions/{id}/similar` | bearer `USER` | implemented |
| `GET /api/admin/fraud/cases` | `/api/admin/fraud/cases` | bearer `ADMIN` | implemented |
| `GET /api/admin/fraud/cases/stats` | `/api/admin/fraud/cases/stats` | bearer `ADMIN` | implemented |
| `GET /api/admin/fraud/cases/{id}` | `/api/admin/fraud/cases/{id}` | bearer `ADMIN` | implemented |
| `PATCH /api/admin/fraud/cases/{id}` | `/api/admin/fraud/cases/{id}` | bearer `ADMIN` | implemented |

Verify direct AI JWT/role enforcement and KrakenD routing:

```bash
curl -s http://localhost:8000/readyz
curl -s http://localhost:8080/api/ai/health
curl -i -X POST http://localhost:8000/api/events -H "x-user-id: 10000000-0000-4000-8000-000000000003"
```

## Run with local RabbitMQ

P06 owns the Compose broker. Start the platform broker and database, then:

```powershell
cd ai-service
.\.venv\Scripts\Activate.ps1
$env:RABBITMQ_URL="amqp://auction:replace-with-local-secret@localhost:5672/"
$env:AI_DATABASE_URL="postgresql+psycopg://ai_app:replace-with-local-secret@localhost:5432/ai_db"
$env:AI_CONSUMER_ENABLED="true"
python -m app
```

Set `AI_CONSUMER_ENABLED=false` to run HTTP without RabbitMQ. In production,
`AI_CONSUMER_ALLOW_DEMO=false` rejects demo events. Development/test accept
demo events unless the flag is explicitly disabled.

Inspect queues and replay from the repository root:

```powershell
npm run rmq:inspect
npm run rmq:replay -- queue.ai.events 10
```

Replay moves confirmed DLQ messages back to the main queue. Fix malformed
payloads before replaying them; the malformed diagnostic is intentionally
preserved in the DLQ body.

## Migrations

Alembic is used because it tracks ordered revisions, supports SQL through
`op.execute()`, and runs PostgreSQL DDL within migration transactions. The
baseline `0001_baseline` is intentionally empty: no domain tables are created
in P02. Alembic owns the `alembic_version` history table. Revisions must be
append-only once applied; do not use `create_all`, reset schemas/volumes, or
edit applied revisions.

Run the command that P06 will invoke in the `ai-migrate` service:

```powershell
python -m app.migrate upgrade
```

The runner validates that `AI_DATABASE_URL` targets `ai_db`, uses the psycopg
driver, and includes a database role. Re-running `upgrade` is safe. A failed
revision aborts and does not record that revision; PostgreSQL transactional
migrations roll back their changes.

Add a migration under `app/migrations/versions/` with the next ordered
revision. Keep SQL owned by this service and use only `ai_db`. P03 adds
`0002_processed_event`, which creates `ProcessedEvent`; P04 adds
`0004_projection_tables`, which creates the projection tables and constraints.
R12 creates `ProductVector` in `0003_product_vector`. P05's
`0005_outbox_event` and R13/F15's `0005_interactions` / `0006_fraud_score`
are joined by `0007_merge_ai_heads`. This merge revision preserves both
histories and allows existing standalone P05 or main databases to upgrade to
one head.

F18's `0009_fraud_case_review` and R16's `0009_recommendation_log` are
joined by `0010_merge_ai_heads`. Both original revisions remain valid, so
databases that have already applied either branch can upgrade without losing
their review or recommendation data.

## JWT and error handling

Protected routers should use `Depends(get_current_principal)` from
`app/security.py`; role-protected routes should use
`Depends(require_role("ADMIN"))` (or another allowed role). The principal
contains `sub` as a UUID and a validated `role`. The dependency verifies an
RS256 signature with the public key from `JWT_PUBLIC_KEY_PATH`, issuer
`online-auction`, audience `online-auction-api`, expiry, and required access
token claims including `type=access`. Invalid/missing credentials return 401;
role failures return 403, using the platform Error envelope. `x-user-id` and
other caller-supplied identity headers are never used.

No debug `whoami` route is included. JWT behavior is exercised through
test-only routes in `tests/test_security.py`, so no debug endpoint can enter a
production build.

## Tests and quality checks

From `ai-service/`:

```powershell
python -m pytest
ruff check app tests
ruff format --check app tests
mypy app
```

Unit tests use temporary keys and SQLite files and need no Docker. P03 unit
tests cover envelope/schema validation, malformed JSON, retry decisions,
registry dispatch, and configuration. P04 unit tests cover UUID/version
guards, event mapping, REST pagination, version protection, and mocked HTTP
success/404/timeout/retry behavior.

The integration tests in `tests/test_messaging_integration.py` are skipped
unless both `AI_TEST_DATABASE_URL` and `RABBITMQ_URL` are set. They use a
per-test queue name and `runId`, do not reset volumes, and clean only their own
rows/queues. They cover duplicate delivery, handler rollback to DLQ, and
malformed JSON.

P04 integration tests in `tests/test_projections_integration.py` are skipped
unless `AI_TEST_DATABASE_URL` is set. They use unique UUIDs and clean only
their own rows; they cover event dedupe/out-of-order/late-start behavior,
handler rollback, category enrichment, and repeated bootstrap.

Run just that opt-in test with `python -m pytest -m integration` after setting
`AI_TEST_DATABASE_URL` to the dedicated `ai_db` URL and `RABBITMQ_URL` to the
local broker.
## Recommendation simulator (R11)

Run from `ai-service/` with Python 3.13. The output directory must be empty.

```powershell
python -m app.simulate.recommendation --seed 42 --start-at 2026-01-01T00:00:00Z --days 28 --users 60 --auctions-per-day 12 --noise-rate 0.15 --output-dir "$env:TEMP/auction-r11-demo"
python -m pytest tests/test_recommendation_simulator.py
```

- `auctions.csv` lists synthetic auction and product UUIDs, seller UUIDs, catalog
  text, category, condition, prices as integer VND strings, and UTC times.
  `publishedAt` tells the evaluator when a listing becomes observable.
- `interactions_train.csv`, `interactions_validation.csv`, and
  `interactions_test.csv` use `eventId,userId,auctionId,type,occurredAt`.
  Events are `view`, `watch`, `bid`, or `won`. Users belong to 3 personas with
  distinct preferred categories and budget ranges, select off-category listings
  at `--noise-rate` (in `[0, 1]`, default `0.15`), and a subset switch category
  mid-run. If the chosen candidate pool (preferred or off-category, excluding the
  user's own auctions) is empty on a day, selection falls back to the non-empty
  complementary pool.
- `manifest.json` records the seed, configuration (including `noiseRate`),
  split boundaries, row counts, `warmStartUserIds`, `coldStartUserIds`, and
  `personaChanges` labels.

Train ends before the validation boundary (`floor(days * 0.7)` days), and
validation ends before the test boundary (`floor(days * 0.85)` days). Both
boundaries are shared, non-overlapping UTC timestamps. Keep `interactions_test.csv`
intact for final evaluation; `warmStartUserIds` (all guaranteed to have train
history) and `coldStartUserIds` (entering only in the test window) are listed
in `manifest.json` so evaluators can report warm-start vs. cold-start slices
separately. At each evaluation timestamp `t`, use only earlier interactions and
listings with `publishedAt <= t`. Manifest labels are for diagnostics and are
excluded from model inputs. Reuse the seed and configuration with a fresh output
directory to reproduce the files.

These CSVs are **offline fixtures** and cannot be POSTed raw to the API. Per
`D01_CONTRACT_DECISIONS.md`, `POST /api/events` only accepts `view` and `watch`,
derives `userId` from the JWT `sub` claim, and requires `Idempotency-Key`;
`bid` and `won` arrive from the RabbitMQ broker (`bid.placed.v1`,
`auction.ended.v1`). Once R13 defines the `ai_db` interaction/projection schema,
R13 can load `auctions.csv` into auction projections and either seed
`interactions_*.csv` into the offline evaluation/training store or replay
`view`/`watch` events via `POST /api/events` (with per-user JWTs and
`Idempotency-Key`) while ingesting `bid`/`won` through the broker projection
path.

## Offline recommendation comparison (T-R02)

Run from `ai-service/` with a fresh R11 output directory:

```powershell
python -m app.simulate.recommendation --seed 42 --days 28 --users 60 --auctions-per-day 12 --output-dir "$env:TEMP/auction-tr02-r11"
python -m app.recommend.evaluate --data "$env:TEMP/auction-tr02-r11" --out ../results/recommendation_metrics.csv
python -m pytest tests/test_recommend_evaluate.py
```

The evaluator reuses the R11 manifest's UTC validation and test boundaries.
It scores one query per user per day from the start of each split. At each
cutoff it uses only earlier events and fits TF-IDF using listings published at
or before that cutoff. After scoring, events in that day's window can contribute
to the next snapshot. A relevant item is an eligible auction with a bid or win
from the user within the next 24 hours, capped at the split boundary. Each
auction is counted once. Macro averages include queries with at least one
eligible relevant auction. The CSV also records unscored and empty queries.

Popularity uses R16's time-decayed popularity component. Content-only uses
cosine similarity to the user's time-decayed TF-IDF centroid. Hybrid combines
the five R16 components. Cold-start queries have no prior visible interactions
and use popularity across all three methods. R11's simulated test entrants are
included starting in the test split. Every method uses the same candidates and
breaks score ties by auction UUID.

The grid uses 0.1 increments over nonnegative weights summing to one and
includes the existing R16 defaults. Selection maximizes warm-start validation
NDCG@10, then Recall@10, then uses fixed grid order. The test split is loaded
after selecting weights. The CSV reports NDCG and Recall at 5 and 10 by method,
split and cohort, with weights, seed, commit and input digest. These are offline
metrics on synthetic data. Production R16 settings are unaffected.

## Product vectors and similar auctions (R12)

R12 fits TF-IDF once per product snapshot. It uses title, description,
`category.name` (or `categoryId` when the name is missing), and condition.
Missing or blank fields contribute no terms. Vectors are L2-normalized and
stored as sparse JSON weights in the AI-owned `ProductVector` table. The
product UUID is the primary key. A rebuild replaces the snapshot in one
transaction and assigns the same `modelVersion` to every row.

To exercise the rebuild offline, set `AI_DATABASE_URL` to a dedicated test
`ai_db` and run the following from `ai-service/` using a fresh output directory:

```powershell
python -m app.migrate upgrade
python -m app.simulate.recommendation --seed 42 --days 7 --users 10 --auctions-per-day 6 --output-dir "$env:TEMP/auction-r12-demo"
python -m app.recommend.rebuild_vectors --auctions-csv "$env:TEMP/auction-r12-demo/auctions.csv"
python -m pytest tests/test_recommend_content.py
```

The rebuild command replaces all existing product vectors in the configured
database. The CSV may include a `categoryId` column for rows with a blank
`category` field. Rows with missing or extra columns fail before any write.
For evaluation at time `t`, supply only the catalog visible at
`t` (`publishedAt <= t` for R11 fixtures) when fitting the snapshot.

Call `load_product_vectors(connection)` to read the current snapshot and pass
it to `rank_similar_auctions(source, candidates, vectors, limit=10)`. The
ranker returns auction IDs and cosine scores, excludes the source auction, and
breaks ties by auction UUID. A missing or empty source vector produces an empty
list, as does a candidate pool with no positive cosine scores. The caller
selects eligible candidates. R14–R16 handle eligibility, fallback, and HTTP
integration. Use an empty, dedicated `AI_TEST_DATABASE_URL` to run the opt-in
PostgreSQL snapshot test.

## Fraud baseline training E1 (F13)

F13 trains the baseline Logistic Regression model (`E1`) on
`data/uci_shill_bidding.csv` using 5-fold `GroupKFold` grouped by `Auction_ID`
so no auction appears in both training and validation splits. The 3 ID columns
(`Record_ID`, `Auction_ID`, `Bidder_ID`) and `Class` are excluded from the
9-feature matrix `X`. Fold-local `SimpleImputer(strategy="median")` +
`StandardScaler()` + `LogisticRegression(class_weight="balanced")` prevents
preprocessing leakage across folds.

Run from `ai-service/` (Python 3.13):

```powershell
python -m app.fraud.train `
  --input ../data/uci_shill_bidding.csv `
  --output-metrics ../results/fraud_e1.csv `
  --output-predictions ../results/fraud_e1_predictions.csv `
  --output-config ../results/fraud_e1_config.json `
  --seed 42 --n-splits 5
python -m pytest tests/test_fraud_train.py
```

Outputs:

- `results/fraud_e1.csv`: per-fold (`fold_1`..`fold_5`), `oof_overall`,
  `fold_mean`, and `fold_std` metrics (`pr_auc`, `roc_auc`, `precision`,
  `recall`, `f1`, confusion counts) with `dataset_sha256` and `git_commit`.
- `results/fraud_e1_predictions.csv`: out-of-fold probability and binary
  predictions for all 6,321 rows.
- `results/fraud_e1_config.json`: E1 hyperparameters, `split_fingerprint_sha256`
  (reused by F16 to guarantee identical folds), and explicit runtime
  compatibility metadata (`compatible_for_direct_runtime_inference: false` due to
  unit/scale differences documented in `RUNTIME_UCI_COMPATIBILITY`).

## Fraud tree training E2/E3 (F16)

F16 trains Random Forest (`E2`) and LightGBM (`E3`) with the exact saved E1
fold assignments from `results/fraud_e1_predictions.csv`. The command verifies
the E1 `split_fingerprint_sha256`, row order, group leakage, and 5-fold coverage
before training. The 9 canonical features, median imputation, and fold-local
standardization are shared with E1. The operating threshold is selected once
from all out-of-fold probabilities by maximum F1.

Run from `ai-service/`:

```powershell
python -m app.fraud.train e2 `
  --data ../data/uci_shill_bidding.csv `
  --out ../results `
  --models models `
  --e1-config ../results/fraud_e1_config.json `
  --e1-predictions ../results/fraud_e1_predictions.csv `
  --e1-metrics ../results/fraud_e1.csv `
  --comparison ../results/fraud_e1_e2_e3_comparison.csv `
  --seed 42 --n-splits 5

python -m app.fraud.train e3 `
  --data ../data/uci_shill_bidding.csv `
  --out ../results `
  --models models `
  --e1-config ../results/fraud_e1_config.json `
  --e1-predictions ../results/fraud_e1_predictions.csv `
  --e1-metrics ../results/fraud_e1.csv `
  --comparison ../results/fraud_e1_e2_e3_comparison.csv `
  --seed 42 --n-splits 5
```

Outputs:

- `results/fraud_e2.csv` / `results/fraud_e3.csv`: per-fold, OOF overall,
  fold mean, and fold standard deviation with seed, commit, config/data hashes,
  library versions, training time, and recall at precision 0.90.
- `results/fraud_e2_predictions.csv` /
  `results/fraud_e3_predictions.csv`: saved OOF probabilities and labels.
- `results/fraud_e2_config.json` / `results/fraud_e3_config.json`: exact
  hyperparameters, threshold-selection rule, split fingerprint, OOF/runtime-
  simulated metrics, and runtime compatibility metadata.
- `results/fraud_e1_e2_e3_comparison.csv`: E1/E2/E3 OOF comparison.
- `ai-service/models/<modelVersion>.joblib`: full-data artifact.
- `ai-service/models/<modelVersion>.metadata.json`: feature order, null handling,
  threshold, versions, metrics, clean-process reload, SHAP, latency, and flags.
- `ai-service/models/<modelVersion>.model_card.md`: purpose, evaluation,
  runtime compatibility, limitations, and artifact verification.

The UCI artifact is **not direct-runtime compatible**. The metadata explicitly
sets `runtime_compatible=false` because runtime v1 has unit/scale differences
and `successive_outbidding=null`. The runtime-simulated OOF evaluation sets that
feature to null and uses the median imputer. F15/F17 must select an artifact only
when `runtime_compatible=true`; otherwise they must keep the rules fallback.
SHAP compatibility is recorded separately as `shap_compatible`.

## Fair UCI comparison E1-E4 (T-F03)

T-F03 compares Logistic Regression (`E1`), Random Forest (`E2`) and LightGBM
(`E3`) on the same 5-fold `GroupKFold` assignments keyed by `Auction_ID`.
The real-data run reuses the authoritative F13 outer fold assignments from its
OOF predictions. For other datasets, equal-sized groups are ordered by Auction_ID
and assigned to the least-loaded fold (ties by fold number). The inner folds
use the same explicit tie-breaking rule, independent of platform sort behavior.
For every outer fold, a 3-fold inner `GroupKFold` selects the threshold on
validation predictions by maximum F1; test labels are never used to select a
threshold or hyperparameters. The command also evaluates both the full 9-feature
matrix and a runtime-simulated mode where `successive_outbidding` is null.

Run from `ai-service/`:

```powershell
python -m app.fraud.compare `
  --data ../data/uci_shill_bidding.csv `
  --out ../results/tf03 `
  --models-dir models `
  --e1-predictions ../results/fraud_e1_predictions.csv `
  --seed 42 --n-splits 5 --inner-n-splits 3 --n-estimators 300 `
  --repeat 2
python -m pytest tests/test_fraud_compare.py
```

Outputs are written to a dedicated directory to preserve F13/F16 training
metrics and prediction/config provenance in `results/`. The command rejects
existing CSVs with an incompatible schema.

Outputs:

- `results/tf03/fraud_e1.csv`, `fraud_e2.csv`, `fraud_e3.csv`: per-fold, pooled
  out-of-fold, fold mean and fold standard deviation for both feature modes,
  with seed, commit, config/data hashes and library versions.
- `results/tf03/fraud_e4.csv`: validation-vs-F16-artifact threshold differences and
  SHAP evidence status.
- `results/tf03/fraud_e4_shap.csv`: deterministic RF/LightGBM explanation samples,
  top-3 positive SHAP features, reason codes, probabilities, additivity and
  stability checks. Each sample uses the exact outer-fold model that scored it,
  and its reported probability must match the held-out prediction. Artifact
  thresholds are compared separately in E4.
- `results/tf03/fraud_e1_e2_e3_comparison.csv`: paired fold differences and a
  conservative conclusion. A model is called better only when the mean
  difference exceeds the fold standard deviation; otherwise the result is
  `not distinguishable`.
- `results/tf03/fraud_compare_config.json`: exact split, threshold and feature-mode
  configuration.

E4 is assumed to mean validation threshold selection plus three-reason SHAP
verification. This is the proposal in `docs/ASSUMPTIONS.md`; it is not a new
runtime contract. The F16 artifact threshold remains unchanged and is only
reported as a comparison. A missing UCI CSV causes an explicit error and no
result file is written.

The UCI benchmark is offline and not evidence of production performance.
Runtime-simulated results are lower because `successive_outbidding` is unavailable
in runtime v1. The current artifacts are not direct-runtime compatible.

## Realtime fraud scoring (F15)

F15 registers `RealtimeFraudScorer.handle_bid_placed` on `bid.placed` immediately
after projection updates inside the same `RabbitMQConsumer` transaction:

- Migration `0006_fraud_score` creates `"FraudScore"` in `ai_db` with JSONB
  `features` and `reasons`, `modelVersion`, `stage` (`realtime` / `post_auction`),
  composite uniqueness `("sourceEventId", "bidderId", "stage")`, and partial
  unique index `"FraudScore_realtime_event_uq"` on `("sourceEventId")` where
  `stage = 'realtime'`.
- Context queries load only `ai_db` projections (`AuctionProjection`,
  `BidProjection`) strictly bounded to `occurredAt <= bidTime` and historical
  auctions with `endedAt < startTime` — zero cross-service DB queries or HTTP
  calls inside the consumer transaction.
- **Rules + compatible model loading:** Evaluates D01 rules (`bidder_tendency >= 0.80`
  with ≥5 history auctions, `bidding_ratio >= 0.50` with ≥6 prefix bids,
  `winning_ratio <= 0.10` with ≥10 history auctions; score = signals / 3,
  flagged when ≥2 signals). Loads `AI_FRAUD_MODEL_PATH` only when its model card
  explicitly declares runtime compatibility (`compatibleForRuntime` /
  `compatible_for_direct_runtime_inference` == `true`), valid `featureNames`,
  `"realtime"` stage support, and a valid threshold in `(0, 1)`; otherwise falls
  back cleanly to `rules-v1`.

Run F15 unit and opt-in PostgreSQL integration tests from `ai-service/`:

```powershell
python -m pytest tests/test_fraud_realtime.py
python -m pytest -m integration tests/test_fraud_realtime_integration.py
```

## Fraud feature extractor unit tests (T-F01)

Run the deterministic feature tests from `ai-service/` without PostgreSQL,
RabbitMQ, Docker, or the UCI CSV:

```powershell
python -m pytest tests/test_fraud_features.py
```

The hand-calculated fixtures cover all nine features, empty and one-bid
prefixes, exact `startTime`/`as_of`/`endedAt` boundaries, same-timestamp
event-version ordering, future bid/history exclusion, runtime v1
`successive_outbidding=null`, input immutability, and input-order invariance.

## Post-auction fraud scoring (F17)

F17 registers `PostAuctionFraudScorer.handle_auction_ended` immediately after
the P04 projection handler. It uses the projection's `endedAt` and only reads
`BidProjection` rows with `occurredAt <= endedAt`. Historical bidder auctions
must end strictly before the current auction `startTime`; the current auction
and future rows are excluded. `successive_outbidding` remains `null` in runtime
v1 and is preserved in JSONB features.
The scorer processes at most `AI_FRAUD_POST_AUCTION_MAX_BIDDERS`, prioritizing
bidder IDs with the largest bid count. For every processed bidder it writes a
`FraudScore` at stage `post_auction`. A compatible model is loaded only when
the card declares `runtime_compatible=true` (or the existing
`runtimeCompatibility` object), supports `post_auction`, and has valid feature
order and threshold. Missing or incompatible artifacts fall back to `rules-v1`.

For model alerts only, a positive SHAP contribution is translated through the
central feature-to-reason table and the top three reasons are retained. SHAP is
run in a thread pool with `AI_FRAUD_SHAP_TIMEOUT_SECONDS`; failures fall back
to rule reasons or `model_threshold_exceeded`. Rule reasons are
`high_seller_concentration`, `high_bidding_ratio`, and `low_winning_ratio`.

When a bidder crosses the threshold, F17 inserts `FraudCase(status=PENDING)`
and `fraud.flagged` outbox data in the same consumer transaction. The unique
`(auctionId,bidderId)` constraint and `ON CONFLICT DO NOTHING` prevent replay
from creating a second case or event. `FraudCase` also stores nullable review
columns (`reviewedBy`, `reviewedAt`, `note`) for F18. F17 does not lock an
account or call another service.

## Admin fraud case review (F18)

F18 exposes four `ADMIN`-only routes under `/api/admin/fraud/cases`:

| Route | Behavior |
| --- | --- |
| `GET /api/admin/fraud/cases` | Paginated list, optional `status=PENDING\|CONFIRMED\|DISMISSED`, `page` default 1, `pageSize` default 20 and maximum 100. Stable order is `createdAt DESC, id DESC`. |
| `GET /api/admin/fraud/cases/stats` | One aggregate query returning `{pending,confirmed,dismissed}` with all three keys. |
| `GET /api/admin/fraud/cases/{id}` | Case detail plus the originating `FraudScore` stage, features, threshold and mode. Missing features remain `null`. |
| `PATCH /api/admin/fraud/cases/{id}` | Atomically review a `PENDING` case as `CONFIRMED` or `DISMISSED`. |

The PATCH body is exactly `{status,note}`. `status` cannot be `PENDING`; `note`
is trimmed and must contain 1–500 characters after trimming. D01 defines the
500-character maximum, so F18 uses it instead of the older 1000-character
example. Extra properties are rejected. `reviewedBy` comes only from JWT `sub`
and a spoofed `x-user-id` or body field has no effect.

The review update is one `UPDATE ... WHERE id = :id AND status = 'PENDING'`
with database `CURRENT_TIMESTAMP` for `reviewedAt`/`updatedAt`. A second
concurrent review receives `409`. Repeating the same actor, status and trimmed
note returns `200` with the existing detail; a different actor or decision
returns `409`. Invalid UUIDs return `400`, and missing cases return `404`.

F17 already created the review columns, so migration `0009_fraud_case_review`
does not add duplicate columns. It adds review consistency and note-length
CHECK constraints plus descending `(createdAt,id)` and
`(status,createdAt,id)` indexes. F18 only updates `FraudCase`: it does not
lock an account, call Auth or another service, publish an event, or write
outbox data. This is intentionally not an account-lock workflow.

Example PATCH request and response:

```json
{"status":"DISMISSED","note":"Đã đối chiếu lịch sử bid"}
```

```json
{
  "id":"10000000-0000-4000-8000-000000000010",
  "auctionId":"10000000-0000-4000-8000-000000000002",
  "bidderId":"10000000-0000-4000-8000-000000000003",
  "status":"DISMISSED",
  "score":0.75,
  "reasons":["high_bidding_ratio"],
  "modelVersion":"rules-v1",
  "createdAt":"2026-01-01T00:00:00Z",
  "flaggedAt":"2026-01-01T00:00:00Z",
  "stage":"post_auction",
  "features":{"successive_outbidding":null},
  "threshold":0.666667,
  "mode":"rules",
  "reviewedBy":"10000000-0000-4000-8000-000000000001",
  "reviewedAt":"2026-01-01T00:01:00Z",
  "note":"Đã đối chiếu lịch sử bid"
}
```

P06 should use the FastAPI `/openapi.json` operation IDs
`ai_get__api_admin_fraud_cases`, `ai_get__api_admin_fraud_cases_stats`,
`ai_get__api_admin_fraud_cases_id`, and
`ai_patch__api_admin_fraud_cases_id`. P08 can use the four routes directly
through KrakenD with bearer `ADMIN`. P06 owns the `contracts/openapi/ai.json`
and KrakenD changes, so F18 does not edit those files.

## Fraud simulator (F14)

F14 generates reproducible synthetic auctions, bids, ground-truth shill labels,
and provenance metadata for offline fraud testing (`T-F02` / `T-F04` / E5). Every
simulated bid obeys backend Auction invariants (UUIDv5 identifiers, UTC `Z`
timestamps, positive integer VND strings, no self-bidding by sellers, no
consecutive bids by the current leader, strictly increasing prices).

Run from `ai-service/` (Python 3.13) into an empty output directory:

```powershell
python -m app.simulate.fraud --seed 42 --history-days 14 --eval-days 7 --output-dir "$env:TEMP/auction-f14-demo"
python -m pytest tests/test_fraud_simulator.py
```

The evaluation split covers four behavioral scenarios alongside normal buyers:

- `solo_shill` (`isShill=1`): concentrated on one seller, bids early and often,
  does not win.
- `colluding_pair` (`isShill=1`): paired accounts sharing a `collusionGroupId`
  that alternate bids to evade the consecutive-leader restriction.
- `adaptive_shill` (`isShill=1`): spreads bids across general sellers and wins
  occasional low-price auctions to evade static thresholds.
- `suspicious_legit` (`isShill=0`): loyal collector concentrated on one seller
  who bids aggressively but genuinely wins auctions (hard negative).

Outputs (`auctions.csv`, `bids.csv`, `labels.csv`, `manifest.json`) mark
`synthetic: true` and `dataOrigin: "f14_fraud_simulator"` so simulated fixtures
remain strictly separated from the real UCI dataset.

## Fraud E5 simulator experiment (T-F04)

E5 runs the real runtime pipeline (`extract_runtime_features` followed by
`score_features`) on F14 simulator labels. It evaluates `(auction, bidder)`
pairs at `endedAt`, uses `feature_mode=runtime`, and records
`successive_outbidding=null`. The default config uses five declared seeds
(`42`–`46`) and the runtime rule defaults.

Run from `ai-service/`:

```powershell
python -m fraud.e5 --config fraud/e5_config.json --out ../results/fraud_e5.csv
python -m pytest tests/test_fraud_e5.py
```

The CSV contains one seed row per scenario plus `scenario=all`, and aggregate
rows with mean and population standard deviation across seeds. `data_source`
is always `simulator`; do not combine these rows with UCI E1–E4 results.
`modelVersion`/`rulesVersion`, threshold source, commit, config hash, library
versions and `after_fix` are recorded for provenance. `--after-fix` marks a
post-fix rerun.

Model mode is intentionally fail-closed. It requires a runtime-compatible
artifact and card; the current RF/LGBM metadata has `runtime_compatible=false`,
so E5 reports rules only and does not invent model results. The `model` CLI
mode rejects the current artifacts.

Known limits: the simulator is designed around the current rules, so it can
overstate the rules' real-world performance; the four behavioral scenarios are
not representative of real users; runtime `successive_outbidding` is null;
model inference is not measured; system latency/load are not measured; and
admin-label calibration remains future work.

## Fraud test suite (T-F02)

Run the deterministic simulator/rules and artifact-contract checks from
`ai-service/` without PostgreSQL or Docker:

```powershell
python -m pytest tests/test_fraud.py
python -m pytest tests/test_fraud_realtime.py tests/test_fraud_post_auction.py tests/test_fraud_routes.py
```

The consolidated `test_fraud.py` uses seed 42 to verify solo/colluding,
adaptive, suspicious-legit, and normal-legit rule outcomes plus compatible
and incompatible artifact fallback. The existing realtime, post-auction, and
admin-route unit files cover atomic scoring/outbox behavior, role matrices,
and review transitions. Opt-in PostgreSQL checks are:

```powershell
python -m pytest -m integration tests/test_fraud_post_auction_integration.py tests/test_fraud_routes_integration.py
```

Set `AI_TEST_DATABASE_URL` to an isolated `ai_db` before running the integration
command. Without it, pytest reports both integration files as skipped.

## Package layout and integration points

```text
app/
  main.py                 App factory, lifespan, and router registration
  __main__.py             Configured local Uvicorn entry point
  config.py               Typed environment configuration
  db.py                   Database and migration readiness check
  security.py             Shared JWT principal and role dependencies
  routers/health.py       Public liveness/readiness routes
  migrations/             Alembic environment and ordered SQL revisions
  messaging/              RabbitMQ consumer, topology, validator, inbox, registry
  projections/            Reserved for P04
  fraud/                  UCI EDA, shared 9-feature extractor, E1 LR trainer (F11-F13); runtime scoring in F15/F17/F18
  recommend/              Product vectors, content ranking, and future recommendation work
  simulate/               Reproducible recommendation (R11) and fraud (F14) simulators
  demo/                   P08 standalone demo static HTTP server (app.demo)
  models/                 Reserved for service-owned models
demo/                     P08 standalone static HTML/JS demo UI and JS fallback tests
tests/                    Unit tests and opt-in database integration tests
```

- **Add a router:** define it under `app/routers/`, then include it in
  `app/main.py` after the AI REST contract is available. P02 deliberately
  defines no business router or AI OpenAPI document.
- **Add a migration:** add a numbered revision in
  `app/migrations/versions/`; P06's `ai-migrate` will run the same
  `python -m app.migrate upgrade` command.
- **Add consumers/startup work:** P03 owns the service consumer in
  `app/messaging/`; P05 provides the outbox relay. Lifecycle startup/
  shutdown stays in `app/main.py`.
- **Read configuration:** use typed settings from `app/config.py`. Database
  configuration is constrained to `ai_db`; do not query or import another
  service's database or code.
- **Use identity/roles:** inject `get_current_principal` or
  `require_role(...)` from `app/security.py`; perform resource ownership checks
  in the business handler when those routes are added.
- **Feature packages:** P04 owns projections; F12/F15/F17/F18 own fraud
  behavior; R12-R16 own recommendations; R11/F14 own simulation; P08 owns
  demo fixtures.

## Decisions and pending platform work

P03 implements the consumer foundation described in the
[D01 decisions](../docs/D01_CONTRACT_DECISIONS.md). D01 confirms
`queue.ai.events`, the three Auction bindings, 5-second retry TTL, and three
retries. P05 provides the `fraud.flagged.v1` event contract and relay; the
remaining business routes and notification integration are assigned in the
[task plan](../Task_Plan_AI.xlsx).

P06 implements `ai-service/Dockerfile`, Compose `ai-migrate`/`ai-service`
services and health probes, isolated `ai_db`/`ai_app` provisioning via
`db-bootstrap`, `contracts/openapi/ai.json`, and KrakenD gateway generation
(`gatewayServices` / `gatewayDocuments` in `scripts/platform/catalog.mjs`).
The remaining demo (P08) and evaluation tasks are tracked in
[the task plan](../Task_Plan_AI.xlsx).
