# P08 Standalone Demo — Recommendations & Admin Fraud Review

Static HTML/CSS/Vanilla ES Module demo served independently from `ai-service` and talking exclusively to the KrakenD REST gateway (`http://localhost:8080` by default).

## Quick start

Start the backend stack as usual (KrakenD, Auth, Auction, Product, Notification, AI):

```bash
docker compose up -d
```

Serve `ai-service/demo/` locally on `http://localhost:3000`:

```bash
# Option A: Python module inside ai-service
cd ai-service && python3 -m app.demo --port 3000

# Option B: Plain Python static file server (works without ai-service running)
python3 -m http.server 3000 --directory ai-service/demo
```

Open <http://localhost:3000> in your browser. KrakenD CORS already allows `http://localhost:3000`.

## Features covered

- **Auth bar:** Sign in with email/password via `POST /api/auth/login` or paste an existing JWT, then fetch verified `sub` and `role` from `GET /api/auth/me`.
- **USER Tab:**
  - **Dành cho bạn** (`GET /api/recommendations/for-me`) with 800 ms `AbortController` timeout and automatic client-side REST fallback when AI times out, fails at network level, or returns `5xx` (plus an optional **Giả lập AI lỗi** checkbox to verify fallback even when `ai-service` is up).
  - **Phiên tương tự** (`GET /api/auctions/{id}/similar`) with quick-pick chips from recent auctions/recommendations, preserving confirmed `404` responses while falling back on AI outages.
  - **Gửi `view` / `watch`** (`POST /api/events`) with client-generated or custom `Idempotency-Key` (1–128 chars) for `202 Accepted` / `409 Conflict` idempotency demos.
- **ADMIN Tab:**
  - Fraud summary cards (`GET /api/admin/fraud/cases/stats`).
  - Filterable, paginated case table (`GET /api/admin/fraud/cases`).
  - **Cảnh báo gian lận (`FRAUD_ALERT`)** panel (`GET /api/notifications` filtered client-side by `type === 'FRAUD_ALERT'`, linking straight into case inspection).
  - Case detail inspector (`GET /api/admin/fraud/cases/{id}`) and review action (`PATCH /api/admin/fraud/cases/{id}` with `CONFIRMED` / `DISMISSED` and 1–500 char note).

## Client REST fallback behavior (D01 / R16)

1. Calls AI through KrakenD with an 800 ms deadline (`AbortController`).
2. Accepts `200` AI responses including empty `items: []` and preserves `400`/`401`/`403`/`404` errors without masking them.
3. On AI timeout, network failure, or `5xx`:
   - For `/similar`, first checks `GET /api/auctions/{id}` and preserves `404` if missing.
   - Queries `GET /api/auctions?status=ACTIVE&sort=ending_soon` and `GET /api/auctions?status=PENDING&sort=starting_soon` across all pages (adding unfiltered pages when filtering by `categoryId` so legacy `categoryId=null` auctions are included).
   - Enriches `categoryId=null` rows via `GET /api/products/{productId}`.
   - Filters to future `ACTIVE` and `PENDING` within `(now, now + 24h]`, excluding user's own auctions, the source auction, and any auction where `GET /api/auctions/{id}/bids` contains `currentUserId` (fail-closed if bid verification fails).
   - Re-checks time eligibility, deduplicates by UUID, ranks by matching category, earliest `endTime`, UUID ascending, and labels results `fallback`.

## Automated tests

```bash
# Client fallback & API tests (Node 24+)
node --test ai-service/demo/tests/fallback.test.js

# Demo static server & asset tests (inside ai-service container or venv)
python -m pytest tests/test_demo.py
```
