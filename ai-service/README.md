# AI Service

FastAPI skeleton for the AI service. It currently provides liveness/readiness,
shared access-token verification, and the Alembic migration runner. It does not
implement business routes, event consumers, projections, or ML models.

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
| `GET /readyz` | Requires a reachable `ai_db` and all Alembic revisions applied; otherwise returns 503. |

Both routes are public. A not-ready response uses the platform envelope:
`{ "code", "message", "requestId", "details"? }`. Valid `X-Request-Id` values are
propagated; otherwise the service creates a UUID. The readiness check does not
include connection strings, SQL, or exception messages in its HTTP response or
logs. Additional readiness dependencies can be incorporated later without
changing these routes' response contract.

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
revision. Keep SQL owned by this service and use only `ai_db`.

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

Unit tests use temporary keys and SQLite files and need no Docker. The test
`tests/test_migrations_integration.py` is skipped unless
`AI_TEST_DATABASE_URL` is set. Only point it at the dedicated `ai_db` database;
it applies the service's migrations twice and checks readiness without
resetting the database or volume.

Run just that opt-in test with `python -m pytest -m integration` after setting
`AI_TEST_DATABASE_URL` to the dedicated `ai_db` URL.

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
  messaging/              Reserved for P03/P05
  projections/            Reserved for P04
  fraud/                  Reserved for F12/F15/F17/F18
  recommend/              Reserved for R12-R16
  simulate/               Reserved for R11/F14
  demo/                   Reserved for P08
  models/                 Reserved for service-owned models
tests/                    Unit tests and opt-in database integration tests
```

- **Add a router:** define it under `app/routers/`, then include it in
  `app/main.py` after the AI REST contract is available. P02 deliberately
  defines no business router or AI OpenAPI document.
- **Add a migration:** add a numbered revision in
  `app/migrations/versions/`; P06's `ai-migrate` will run the same
  `python -m app.migrate upgrade` command.
- **Add consumers/startup work:** P03/P05 may add service-owned consumer code
  in `app/messaging/` and integrate lifecycle startup/shutdown through the
  lifespan in `app/main.py`. No broker configuration or consumer is active in
  P02.
- **Read configuration:** use typed settings from `app/config.py`. Database
  configuration is constrained to `ai_db`; do not query or import another
  service's database or code.
- **Use identity/roles:** inject `get_current_principal` or
  `require_role(...)` from `app/security.py`; perform resource ownership checks
  in the business handler when those routes are added.
- **Feature packages:** P04 owns projections; F12/F15/F17/F18 own fraud
  behavior; R12-R16 own recommendations; R11/F14 own simulation; P08 owns
  demo fixtures. These packages contain no business implementation yet.

## Decisions and pending platform work

P02 implements the service foundation described in the [D01 decisions](../docs/D01_CONTRACT_DECISIONS.md). The seven business APIs and the fraud.flagged event are assigned to later tasks in the [task plan](../Task_Plan_AI.xlsx).

P06 remains responsible for the Dockerfile, Compose services and health
probes, `ai_db` and its dedicated role, KrakenD routing, and passing the
runtime configuration to `ai-service` and `ai-migrate`. This P02 change does
not modify those platform files.
