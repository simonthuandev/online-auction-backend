"""Isolated integration stack configuration and deterministic fixtures for P09/T-P01/T-P02."""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit
from uuid import UUID, uuid4

import httpx
from dotenv import dotenv_values
from jsonschema import Draft202012Validator, FormatChecker

from app.config import validate_ai_database_url

REPO_ROOT = Path(__file__).resolve().parents[2]
LOAD_CONFIG_PATH = Path(__file__).resolve().parent / "fixtures" / "load_config.json"
EVENT_SCHEMA_DIR = REPO_ROOT / "contracts" / "events"
ISOLATED_PROJECT_PATTERN = re.compile(r"^[a-z0-9-]*(verify|test)[a-z0-9-]*$")
DEV_DEFAULT_PORTS = frozenset(
    {5432, 6379, 5672, 15672, 8080, 3001, 3002, 3003, 3004, 3005, 3006, 8000, 3000}
)
DEFAULT_REFERENCE_UTC = datetime(2026, 12, 24, 0, 0, 0, tzinfo=UTC)

EVENT_SCHEMA_FILES: dict[str, str] = {
    "auction.started": "auction.started.v1.json",
    "bid.placed": "bid.placed.v1.json",
    "auction.ended": "auction.ended.v1.json",
    "payment.succeeded": "payment.succeeded.v1.json",
    "fraud.flagged": "fraud.flagged.v1.json",
}

SEED_ACCOUNTS: dict[str, dict[str, str]] = {
    "admin": {
        "id": "10000000-0000-4000-8000-000000000001",
        "email": "admin@auction.test",
        "role": "ADMIN",
    },
    "seller": {
        "id": "10000000-0000-4000-8000-000000000002",
        "email": "seller@auction.test",
        "role": "SELLER",
    },
    "bidder": {
        "id": "10000000-0000-4000-8000-000000000003",
        "email": "bidder@auction.test",
        "role": "USER",
    },
    "bidder2": {
        "id": "10000000-0000-4000-8000-000000000004",
        "email": "bidder2@auction.test",
        "role": "USER",
    },
}

HEALTH_SERVICES = (
    "auth",
    "product",
    "auction",
    "order",
    "payment",
    "notification",
    "ai",
)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _deterministic_uuid(rng: random.Random) -> str:
    return str(UUID(int=rng.getrandbits(128), version=4))


def _validate_isolated_ports(ports: Mapping[str, Any]) -> None:
    seen_ports: set[int] = set()
    for name, value in ports.items():
        if not isinstance(value, int) or isinstance(value, bool) or not (1024 <= value <= 65535):
            raise ValueError(f"Invalid port value for {name}")
        if value in DEV_DEFAULT_PORTS:
            raise ValueError(f"Isolated port {name}={value} collides with dev default ports")
        if value in seen_ports:
            raise ValueError(f"Duplicate isolated port {value}")
        seen_ports.add(value)


def validate_benchmark_config(config: Mapping[str, Any]) -> None:
    """Validate that load_config.json preserves all D01 targets and isolated port rules."""
    stack = config.get("stack")
    workload = config.get("workload")
    targets = config.get("targets")
    provenance = config.get("provenance")
    if not all(isinstance(section, Mapping) for section in (stack, workload, targets, provenance)):
        raise ValueError("Benchmark config must include stack, workload, targets, and provenance")

    assert isinstance(stack, Mapping)
    assert isinstance(workload, Mapping)
    assert isinstance(targets, Mapping)
    assert isinstance(provenance, Mapping)

    if stack.get("platformDemoEnabled") is not False:
        raise ValueError("stack.platformDemoEnabled must be false")
    if stack.get("aiConsumerAllowDemo") is not False:
        raise ValueError("stack.aiConsumerAllowDemo must be false")
    if stack.get("resetVolumes") is not False:
        raise ValueError("stack.resetVolumes must be false")
    if not ISOLATED_PROJECT_PATTERN.match(str(stack.get("recommendedProjectName", ""))):
        raise ValueError("stack.recommendedProjectName must satisfy isolated project pattern")

    ports = stack.get("ports")
    if not isinstance(ports, Mapping) or not ports:
        raise ValueError("stack.ports must be a non-empty mapping")
    _validate_isolated_ports(ports)

    if workload.get("warmupRequests") != 30:
        raise ValueError("workload.warmupRequests must be 30 per D01")
    if workload.get("measuredRequestsPerRoute") != 300:
        raise ValueError("workload.measuredRequestsPerRoute must be 300 per D01")
    if workload.get("concurrency") != 5:
        raise ValueError("workload.concurrency must be 5 per D01")

    recommendations = targets.get("recommendations")
    bid_comparison = targets.get("bidComparison")
    if not isinstance(recommendations, Mapping) or not isinstance(bid_comparison, Mapping):
        raise ValueError("targets must contain recommendations and bidComparison")
    if recommendations.get("p95MaxMs") != 500:
        raise ValueError("recommendations.p95MaxMs must be 500 per D01")
    if recommendations.get("reportErrorRate") is not True:
        raise ValueError("recommendations.reportErrorRate must be true per D01")
    if bid_comparison.get("modes") != ["ai_disabled", "ai_enabled"]:
        raise ValueError("bidComparison.modes must be ['ai_disabled', 'ai_enabled']")
    if bid_comparison.get("maxP95IncreasePct") != 10.0:
        raise ValueError("bidComparison.maxP95IncreasePct must be 10.0 per D01")
    if bid_comparison.get("requireValidBids") is not True:
        raise ValueError("bidComparison.requireValidBids must be true")


def load_benchmark_config(path: Path = LOAD_CONFIG_PATH) -> dict[str, Any]:
    """Load and validate the locked D01 load and p95 configuration."""
    with path.open(encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError("Benchmark config must be a JSON object")
    validate_benchmark_config(data)
    return data


@dataclass(frozen=True)
class IntegrationStackConfig:
    """Validated isolated Compose stack configuration (never points at personal dev DB/env)."""

    project: str
    env_file: Path
    gateway_port: int
    ai_port: int
    auth_port: int
    product_port: int
    auction_port: int
    order_port: int
    payment_port: int
    notification_port: int
    postgres_port: int
    redis_port: int
    rabbitmq_port: int
    ai_database_url: str
    rabbitmq_url: str
    seed_password: str
    platform_admin_key: str
    platform_demo_enabled: str
    ai_consumer_allow_demo: str

    @property
    def gateway_url(self) -> str:
        return f"http://127.0.0.1:{self.gateway_port}"

    @property
    def ai_direct_url(self) -> str:
        return f"http://127.0.0.1:{self.ai_port}"

    @property
    def auth_direct_url(self) -> str:
        return f"http://127.0.0.1:{self.auth_port}"

    @property
    def product_direct_url(self) -> str:
        return f"http://127.0.0.1:{self.product_port}"

    @property
    def auction_direct_url(self) -> str:
        return f"http://127.0.0.1:{self.auction_port}"

    @property
    def order_direct_url(self) -> str:
        return f"http://127.0.0.1:{self.order_port}"

    @property
    def payment_direct_url(self) -> str:
        return f"http://127.0.0.1:{self.payment_port}"

    @property
    def notification_direct_url(self) -> str:
        return f"http://127.0.0.1:{self.notification_port}"

    def compose_cmd(self, *subcommand: str) -> list[str]:
        """Build a docker compose command bound to this isolated project without volume resets."""
        if not subcommand:
            raise ValueError("docker compose subcommand is required")
        forbidden_tokens = {"-v", "--volumes", "reset"}
        for token in subcommand:
            if token.strip().lower() in forbidden_tokens:
                raise ValueError(f"Forbidden volume/reset flag in compose command: {token}")
        return [
            "docker",
            "compose",
            "--env-file",
            str(self.env_file),
            "-p",
            self.project,
            *subcommand,
        ]


def _parse_port(values: Mapping[str, str], key: str) -> int:
    raw = values.get(key, "").strip()
    if not raw:
        raise ValueError(f"{key} must be explicit in the isolated Compose env")
    try:
        port = int(raw)
    except ValueError as error:
        raise ValueError(f"Invalid integer port for {key}") from error
    if not (1 <= port <= 65535):
        raise ValueError(f"Out-of-range port for {key}")
    return port


def _validate_local_endpoint(url: str, name: str, port: int, schemes: set[str]) -> None:
    try:
        endpoint = urlsplit(url)
        valid = (
            endpoint.scheme in schemes
            and endpoint.hostname in {"localhost", "127.0.0.1", "::1"}
            and endpoint.port == port
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(f"{name} must use a local endpoint on isolated port {port}")


def load_integration_stack_config(
    project: str | None = None,
    env_file: str | Path | None = None,
    *,
    require_demo_disabled: bool = True,
) -> IntegrationStackConfig:
    """Load and verify an isolated integration stack configuration."""
    resolved_project = (project or os.environ.get("PLATFORM_TEST_PROJECT") or "").strip()
    if not ISOLATED_PROJECT_PATTERN.match(resolved_project):
        raise ValueError("PLATFORM_TEST_PROJECT must match ^[a-z0-9-]*(verify|test)[a-z0-9-]*$")

    raw_env_file = str(env_file or os.environ.get("PLATFORM_ENV_FILE") or "").strip()
    if not raw_env_file:
        raise ValueError("PLATFORM_ENV_FILE is required for isolated integration stack")

    env_path = Path(raw_env_file).resolve()
    if env_path.name.lower() == ".env":
        raise ValueError("PLATFORM_ENV_FILE must not target the personal .env file")
    if not env_path.is_file():
        raise ValueError(f"PLATFORM_ENV_FILE does not exist: {env_path}")

    raw_values = dotenv_values(env_path)
    values = {k: str(v) for k, v in raw_values.items() if v is not None}

    platform_demo_enabled = values.get("PLATFORM_DEMO_ENABLED", "").strip().lower()
    ai_consumer_allow_demo = values.get("AI_CONSUMER_ALLOW_DEMO", "false").strip().lower()
    if require_demo_disabled and platform_demo_enabled != "false":
        raise ValueError("Isolated integration stack requires PLATFORM_DEMO_ENABLED=false")
    if require_demo_disabled and ai_consumer_allow_demo != "false":
        raise ValueError("Isolated integration stack requires AI_CONSUMER_ALLOW_DEMO=false")

    port_names = load_benchmark_config()["stack"]["ports"]
    ports = {
        name: _parse_port(values, name)
        for name in port_names
        if name != "DEMO_PORT" or name in values
    }
    _validate_isolated_ports(ports)
    postgres_port = ports["POSTGRES_PORT"]
    ai_db_user = values.get("AI_DB_USER", "").strip()
    ai_db_password = values.get("AI_DB_PASSWORD", "")
    ai_database_url = values.get("AI_DATABASE_URL", "").strip()
    if not ai_database_url and ai_db_user and ai_db_password:
        ai_database_url = (
            f"postgresql+psycopg://{quote(ai_db_user, safe='')}:{quote(ai_db_password, safe='')}"
            f"@localhost:{postgres_port}/ai_db"
        )
    if not ai_database_url:
        raise ValueError("AI_DATABASE_URL (or AI_DB_USER/AI_DB_PASSWORD) is missing")
    _validate_local_endpoint(
        ai_database_url, "AI_DATABASE_URL", postgres_port, {"postgresql", "postgresql+psycopg"}
    )
    validate_ai_database_url(ai_database_url)

    rabbitmq_port = ports["RABBITMQ_PORT"]
    rabbitmq_user = values.get("RABBITMQ_USER", "auction").strip() or "auction"
    rabbitmq_password = values.get("RABBITMQ_PASSWORD", "")
    rabbitmq_url = values.get("RABBITMQ_URL", "").strip()
    if not rabbitmq_url and rabbitmq_password:
        rabbitmq_url = (
            f"amqp://{quote(rabbitmq_user, safe='')}:{quote(rabbitmq_password, safe='')}"
            f"@localhost:{rabbitmq_port}"
        )
    if not rabbitmq_url:
        raise ValueError("RABBITMQ_URL is missing in isolated integration env file")
    _validate_local_endpoint(rabbitmq_url, "RABBITMQ_URL", rabbitmq_port, {"amqp", "amqps"})

    return IntegrationStackConfig(
        project=resolved_project,
        env_file=env_path,
        gateway_port=ports["API_GATEWAY_PORT"],
        ai_port=ports["AI_PORT"],
        auth_port=ports["AUTH_PORT"],
        product_port=ports["PRODUCT_PORT"],
        auction_port=ports["AUCTION_PORT"],
        order_port=ports["ORDER_PORT"],
        payment_port=ports["PAYMENT_PORT"],
        notification_port=ports["NOTIFICATION_PORT"],
        postgres_port=postgres_port,
        redis_port=ports["REDIS_PORT"],
        rabbitmq_port=rabbitmq_port,
        ai_database_url=ai_database_url,
        rabbitmq_url=rabbitmq_url,
        seed_password=values.get("SEED_PASSWORD", ""),
        platform_admin_key=values.get("PLATFORM_ADMIN_KEY", ""),
        platform_demo_enabled=platform_demo_enabled,
        ai_consumer_allow_demo=ai_consumer_allow_demo,
    )


def validate_event_envelope(
    event: Mapping[str, Any],
    schema_dir: Path = EVENT_SCHEMA_DIR,
) -> None:
    """Validate an event dict against contracts/events/*.json."""
    event_name = event.get("eventName")
    if not isinstance(event_name, str) or event_name not in EVENT_SCHEMA_FILES:
        raise ValueError(f"Unsupported eventName: {event_name!r}")
    schema_path = schema_dir / EVENT_SCHEMA_FILES[event_name]
    with schema_path.open(encoding="utf-8") as handle:
        schema = json.load(handle)
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    error = next(iter(validator.iter_errors(dict(event))), None)
    if error is not None:
        raise ValueError(f"Event {event_name} failed schema validation: {error.message}")


def generate_valid_bid_schedule(
    auction_ids: list[str],
    *,
    total_requests: int,
    starting_price: int = 100_000,
    bid_increment: int = 10_000,
    seed: int = 42,
    run_id: str | None = None,
) -> list[dict[str, Any]]:
    """Build deterministic valid bids across auction pool without consecutive same-bidder bids."""
    if not auction_ids:
        raise ValueError("auction_ids must not be empty")
    if total_requests < 1:
        raise ValueError("total_requests must be >= 1")
    if starting_price <= 0 or bid_increment <= 0:
        raise ValueError("starting_price and bid_increment must be positive")

    rng = random.Random(seed + 101)
    effective_run_id = run_id or _deterministic_uuid(rng)
    bidders = ("bidder", "bidder2")
    per_auction_step: dict[str, int] = {auction_id: 0 for auction_id in auction_ids}
    schedule: list[dict[str, Any]] = []

    for index in range(total_requests):
        worker_index = index % len(auction_ids)
        auction_id = auction_ids[worker_index]
        step = per_auction_step[auction_id]
        per_auction_step[auction_id] = step + 1

        bidder_key = bidders[step % len(bidders)]
        amount = starting_price + step * bid_increment
        schedule.append(
            {
                "sequence": index,
                "workerIndex": worker_index,
                "auctionId": auction_id,
                "bidderAccountKey": bidder_key,
                "bidderId": SEED_ACCOUNTS[bidder_key]["id"],
                "amount": str(amount),
                "idempotencyKey": f"p09-{effective_run_id[:8]}-bid-{index:04d}-{step:03d}",
            }
        )

    return schedule


def build_integration_fixture_bundle(
    *,
    seed: int = 42,
    run_id: str | None = None,
    now: datetime | None = None,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a deterministic, contract-valid fixture bundle for P09, T-P01, and T-P02."""
    benchmark_config = dict(config) if config is not None else load_benchmark_config()
    rng = random.Random(seed)
    ref_now = (now or DEFAULT_REFERENCE_UTC).astimezone(UTC)
    effective_run_id = run_id or _deterministic_uuid(rng)
    short_tag = effective_run_id[:8]

    categories = [
        {
            "key": "electronics",
            "name": f"P09 Electronics {short_tag}",
            "description": "Integration test category for camera and electronics auctions",
        },
        {
            "key": "collectibles",
            "name": f"P09 Collectibles {short_tag}",
            "description": "Integration test category for vintage mechanical collectibles",
        },
    ]

    products = [
        {
            "key": "bench_cam_0",
            "categoryKey": "electronics",
            "title": f"Vintage Rangefinder Camera {short_tag}-0",
            "description": "Classic 35mm mechanical film camera with leather case and lens.",
            "condition": "LIKE_NEW",
            "images": [
                {"url": "https://cdn.example.test/p09/camera-0.jpg", "isPrimary": True},
            ],
        },
        {
            "key": "bench_cam_1",
            "categoryKey": "electronics",
            "title": f"Mirrorless Studio Camera {short_tag}-1",
            "description": "Digital mirrorless camera body for studio auction benchmark.",
            "condition": "NEW",
            "images": [
                {"url": "https://cdn.example.test/p09/camera-1.jpg", "isPrimary": True},
            ],
        },
        {
            "key": "bench_lens_2",
            "categoryKey": "electronics",
            "title": f"Prime 50mm Camera Lens {short_tag}-2",
            "description": "Fast aperture camera lens compatible with rangefinder bodies.",
            "condition": "USED",
            "images": [
                {"url": "https://cdn.example.test/p09/lens-2.jpg", "isPrimary": True},
            ],
        },
        {
            "key": "bench_watch_3",
            "categoryKey": "collectibles",
            "title": f"Swiss Mechanical Watch {short_tag}-3",
            "description": "Automatic wristwatch collectible with sapphire crystal.",
            "condition": "LIKE_NEW",
            "images": [
                {"url": "https://cdn.example.test/p09/watch-3.jpg", "isPrimary": True},
            ],
        },
        {
            "key": "bench_pen_4",
            "categoryKey": "collectibles",
            "title": f"Collector Fountain Pen {short_tag}-4",
            "description": "Limited edition gold nib fountain pen in presentation box.",
            "condition": "NEW",
            "images": [
                {"url": "https://cdn.example.test/p09/pen-4.jpg", "isPrimary": True},
            ],
        },
        {
            "key": "pending_cam_5",
            "categoryKey": "electronics",
            "title": f"Upcoming Film Camera Body {short_tag}-5",
            "description": "Scheduled 35mm film camera opening within 24 hours.",
            "condition": "USED",
            "images": [
                {"url": "https://cdn.example.test/p09/camera-5.jpg", "isPrimary": True},
            ],
        },
        {
            "key": "legacy_no_cat_6",
            "categoryKey": "collectibles",
            "legacyNullAuctionCategory": True,
            "title": f"Vintage Pocket Chronograph {short_tag}-6",
            "description": "Legacy collectible fixture for fallback Product category enrichment.",
            "condition": "USED",
            "images": [
                {"url": "https://cdn.example.test/p09/chronograph-6.jpg", "isPrimary": True},
            ],
        },
    ]

    bid_cfg = benchmark_config["targets"]["bidComparison"]
    pool_size = int(bid_cfg["auctionsPerBenchmarkPool"])
    starting_price = str(bid_cfg["startingPriceVnd"])
    bid_increment = str(bid_cfg["bidIncrementVnd"])
    workload = benchmark_config["workload"]
    total_bids = int(workload["warmupRequests"]) + int(workload["measuredRequestsPerRoute"])

    benchmark_auction_ids = [_deterministic_uuid(rng) for _ in range(pool_size)]
    recommendation_auctions = [
        {
            "key": f"bench_{idx}",
            "plannedAuctionId": benchmark_auction_ids[idx],
            "productKey": products[idx]["key"],
            "role": "bid_benchmark_and_active_rec",
            "startingPrice": starting_price,
            "bidIncrement": bid_increment,
            "startTime": _iso_utc(ref_now + timedelta(seconds=8)),
            "endTime": _iso_utc(ref_now + timedelta(hours=2)),
            "idempotencyKey": f"p09-{short_tag}-auc-bench-{idx}",
        }
        for idx in range(pool_size)
    ]
    recommendation_auctions.append(
        {
            "key": "pending_within_24h",
            "plannedAuctionId": _deterministic_uuid(rng),
            "productKey": "pending_cam_5",
            "role": "pending_within_24h",
            "startingPrice": starting_price,
            "bidIncrement": bid_increment,
            "startTime": _iso_utc(ref_now + timedelta(hours=2)),
            "endTime": _iso_utc(ref_now + timedelta(hours=6)),
            "idempotencyKey": f"p09-{short_tag}-auc-pending-5",
        }
    )
    recommendation_auctions.append(
        {
            "key": "legacy_fallback",
            "plannedAuctionId": _deterministic_uuid(rng),
            "productKey": "legacy_no_cat_6",
            "role": "fallback_category_enrichment",
            "startingPrice": starting_price,
            "bidIncrement": bid_increment,
            "startTime": _iso_utc(ref_now + timedelta(seconds=8)),
            "endTime": _iso_utc(ref_now + timedelta(hours=3)),
            "idempotencyKey": f"p09-{short_tag}-auc-legacy-6",
        }
    )

    bid_schedule = generate_valid_bid_schedule(
        benchmark_auction_ids,
        total_requests=total_bids,
        starting_price=int(starting_price),
        bid_increment=int(bid_increment),
        seed=seed,
        run_id=effective_run_id,
    )

    interactions = [
        {
            "userAccountKey": "bidder",
            "auctionId": benchmark_auction_ids[0],
            "type": "view",
            "occurredAt": _iso_utc(ref_now - timedelta(minutes=10)),
            "idempotencyKey": f"p09-{short_tag}-evt-view-0",
        },
        {
            "userAccountKey": "bidder",
            "auctionId": benchmark_auction_ids[1],
            "type": "watch",
            "occurredAt": _iso_utc(ref_now - timedelta(minutes=5)),
            "idempotencyKey": f"p09-{short_tag}-evt-watch-1",
        },
    ]

    # Schema-valid RMQ event fixtures for T-P01 (duplicate, rollback, DLQ, FRAUD_ALERT)
    evt_auction_id = _deterministic_uuid(rng)
    evt_product_id = _deterministic_uuid(rng)
    evt_case_id = _deterministic_uuid(rng)
    seller_id = SEED_ACCOUNTS["seller"]["id"]
    bidder_id = SEED_ACCOUNTS["bidder"]["id"]
    corr_id = effective_run_id

    auction_started = {
        "eventId": _deterministic_uuid(rng),
        "eventName": "auction.started",
        "schemaVersion": 1,
        "occurredAt": _iso_utc(ref_now),
        "producer": "auction",
        "aggregateId": evt_auction_id,
        "aggregateVersion": 1,
        "correlationId": corr_id,
        "payload": {
            "auctionId": evt_auction_id,
            "productId": evt_product_id,
            "sellerId": seller_id,
            "startTime": _iso_utc(ref_now),
            "endTime": _iso_utc(ref_now + timedelta(hours=1)),
        },
    }
    bid_placed = {
        "eventId": _deterministic_uuid(rng),
        "eventName": "bid.placed",
        "schemaVersion": 1,
        "occurredAt": _iso_utc(ref_now + timedelta(minutes=1)),
        "producer": "auction",
        "aggregateId": evt_auction_id,
        "aggregateVersion": 2,
        "correlationId": corr_id,
        "payload": {
            "auctionId": evt_auction_id,
            "productId": evt_product_id,
            "productTitle": products[0]["title"],
            "newBidderId": bidder_id,
            "previousBidderId": None,
            "currentPrice": "100000",
            "currency": "VND",
            "bidTime": _iso_utc(ref_now + timedelta(minutes=1)),
        },
    }
    auction_ended = {
        "eventId": _deterministic_uuid(rng),
        "eventName": "auction.ended",
        "schemaVersion": 1,
        "occurredAt": _iso_utc(ref_now + timedelta(hours=1)),
        "producer": "auction",
        "aggregateId": evt_auction_id,
        "aggregateVersion": 3,
        "correlationId": corr_id,
        "payload": {
            "auctionId": evt_auction_id,
            "productId": evt_product_id,
            "productTitle": products[0]["title"],
            "productThumbnail": "https://cdn.example.test/p09/camera-0.jpg",
            "sellerId": seller_id,
            "winnerId": bidder_id,
            "finalPrice": "100000",
            "currency": "VND",
            "endedAt": _iso_utc(ref_now + timedelta(hours=1)),
        },
    }
    fraud_flagged = {
        "eventId": _deterministic_uuid(rng),
        "eventName": "fraud.flagged",
        "schemaVersion": 1,
        "occurredAt": _iso_utc(ref_now + timedelta(hours=1, seconds=5)),
        "producer": "ai",
        "aggregateId": evt_case_id,
        "aggregateVersion": 1,
        "correlationId": corr_id,
        "payload": {
            "caseId": evt_case_id,
            "auctionId": evt_auction_id,
            "bidderId": bidder_id,
            "score": 0.85,
            "reasons": ["bidder_tendency", "bidding_ratio"],
            "modelVersion": "rules-v1",
            "flaggedAt": _iso_utc(ref_now + timedelta(hours=1, seconds=5)),
        },
    }

    for envelope in (auction_started, bid_placed, auction_ended, fraud_flagged):
        validate_event_envelope(envelope)

    return {
        "meta": {
            "seed": seed,
            "runId": effective_run_id,
            "generatedAt": _iso_utc(ref_now),
        },
        "accounts": SEED_ACCOUNTS,
        "categories": categories,
        "products": products,
        "auctions": recommendation_auctions,
        "bidBenchmarkPoolPlannedIds": benchmark_auction_ids,
        "bidSchedule": bid_schedule,
        "interactions": interactions,
        "events": {
            "auctionStarted": auction_started,
            "bidPlaced": bid_placed,
            "auctionEnded": auction_ended,
            "fraudFlagged": fraud_flagged,
            "malformedJsonText": '{"eventName":"bid.placed",',
        },
    }


def check_isolated_stack_health(
    config: IntegrationStackConfig,
    *,
    timeout_seconds: float = 5.0,
) -> dict[str, Any]:
    """Verify KrakenD, all 7 service health endpoints, AI /readyz, and disabled demo probes."""
    results: dict[str, Any] = {
        "project": config.project,
        "gatewayUrl": config.gateway_url,
        "gatewayHealth": {},
    }
    with httpx.Client(timeout=timeout_seconds) as client:
        for service in HEALTH_SERVICES:
            response = client.get(f"{config.gateway_url}/api/{service}/health")
            if response.status_code != 200:
                raise RuntimeError(
                    f"Gateway health check failed for {service}: HTTP {response.status_code}"
                )
            results["gatewayHealth"][service] = response.json()

        ai_ready = client.get(f"{config.ai_direct_url}/readyz")
        if ai_ready.status_code != 200:
            raise RuntimeError(f"AI /readyz failed: HTTP {ai_ready.status_code}")
        results["aiReadyz"] = ai_ready.json()

        probe_id = "00000000-0000-4000-8000-000000000001"
        probe_url = f"{config.auction_direct_url}/_platform/probes/{probe_id}"
        probe_res = client.get(
            probe_url,
            headers={"x-service-key": config.platform_admin_key},
        )
        if probe_res.status_code != 404:
            raise RuntimeError(
                f"Expected demo probe endpoint to be disabled (404), got {probe_res.status_code}"
            )
        results["demoProbeDisabled"] = True

    return results


def _login_user(
    client: httpx.Client, gateway_url: str, email: str, password: str
) -> dict[str, str]:
    response = client.post(
        f"{gateway_url}/api/auth/login",
        json={"email": email, "password": password},
    )
    if response.status_code != 200:
        raise RuntimeError(f"Login failed for {email}: HTTP {response.status_code}")
    return dict(response.json())


def _wait_for_auction_status(
    client: httpx.Client,
    gateway_url: str,
    auction_id: str,
    target_statuses: set[str],
    *,
    timeout_seconds: float = 45.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        res = client.get(f"{gateway_url}/api/auctions/{auction_id}")
        if res.status_code == 200:
            data = res.json()
            if data.get("status") in target_statuses:
                return dict(data)
        time.sleep(0.5)
    raise TimeoutError(f"Auction {auction_id} did not reach {sorted(target_statuses)}")


def seed_isolated_stack_fixtures(
    config: IntegrationStackConfig,
    *,
    seed: int = 42,
    output_manifest: Path | None = None,
) -> dict[str, Any]:
    """Seed deterministic categories, products, auctions, and interactions via public REST."""
    if not config.seed_password:
        raise ValueError("SEED_PASSWORD is required in isolated env file to seed REST fixtures")

    now = datetime.now(UTC)
    bundle = build_integration_fixture_bundle(seed=seed, now=now, run_id=str(uuid4()))
    run_id = bundle["meta"]["runId"]
    created_categories: dict[str, str] = {}
    created_products: dict[str, str] = {}
    created_auctions: dict[str, dict[str, Any]] = {}
    auction_ids: dict[str, str] = {}
    interactions: list[dict[str, Any]] = []

    with httpx.Client(timeout=10.0) as client:
        tokens = {
            key: _login_user(client, config.gateway_url, acc["email"], config.seed_password)[
                "accessToken"
            ]
            for key, acc in SEED_ACCOUNTS.items()
        }

        for category in bundle["categories"]:
            cat_res = client.post(
                f"{config.gateway_url}/api/categories",
                headers={"Authorization": f"Bearer {tokens['admin']}"},
                json={"name": category["name"], "description": category["description"]},
            )
            if cat_res.status_code == 201:
                created_categories[category["key"]] = cat_res.json()["id"]
            elif cat_res.status_code == 409:
                search_res = client.get(
                    f"{config.gateway_url}/api/categories",
                    params={"search": category["name"], "pageSize": 20},
                )
                matches = [
                    item
                    for item in search_res.json().get("items", [])
                    if item.get("name") == category["name"]
                ]
                if not matches:
                    raise RuntimeError(f"Failed to resolve category {category['name']}")
                created_categories[category["key"]] = matches[0]["id"]
            else:
                raise RuntimeError(
                    f"Create category failed ({category['key']}): HTTP {cat_res.status_code}"
                )

        for product in bundle["products"]:
            prod_res = client.post(
                f"{config.gateway_url}/api/products",
                headers={"Authorization": f"Bearer {tokens['seller']}"},
                json={
                    "categoryId": created_categories[product["categoryKey"]],
                    "title": product["title"],
                    "description": product["description"],
                    "condition": product["condition"],
                    "images": product["images"],
                },
            )
            if prod_res.status_code != 201:
                raise RuntimeError(
                    f"Create product failed ({product['key']}): HTTP {prod_res.status_code}"
                )
            product_id = prod_res.json()["id"]
            ready_res = client.patch(
                f"{config.gateway_url}/api/products/{product_id}",
                headers={"Authorization": f"Bearer {tokens['seller']}"},
                json={"status": "READY"},
            )
            if ready_res.status_code != 200:
                raise RuntimeError(
                    f"Ready product failed ({product['key']}): HTTP {ready_res.status_code}"
                )
            created_products[product["key"]] = product_id

        for auction in bundle["auctions"]:
            elapsed = datetime.now(UTC) - now
            auc_res = client.post(
                f"{config.gateway_url}/api/auctions",
                headers={
                    "Authorization": f"Bearer {tokens['seller']}",
                    "Idempotency-Key": auction["idempotencyKey"],
                },
                json={
                    "productId": created_products[auction["productKey"]],
                    "startingPrice": auction["startingPrice"],
                    "bidIncrement": auction["bidIncrement"],
                    "startTime": _iso_utc(datetime.fromisoformat(auction["startTime"]) + elapsed),
                    "endTime": _iso_utc(datetime.fromisoformat(auction["endTime"]) + elapsed),
                },
            )
            if auc_res.status_code not in {201, 202}:
                raise RuntimeError(
                    f"Create auction failed ({auction['key']}): HTTP {auc_res.status_code}"
                )
            auction_ids[auction["plannedAuctionId"]] = auc_res.json()["id"]

        for auction in bundle["auctions"]:
            auction_id = auction_ids[auction["plannedAuctionId"]]
            target_statuses = {"PENDING"} if auction["role"] == "pending_within_24h" else {"ACTIVE"}
            settled = _wait_for_auction_status(
                client, config.gateway_url, auction_id, target_statuses
            )
            created_auctions[auction["key"]] = settled

        bench_ids = [auction_ids[planned] for planned in bundle["bidBenchmarkPoolPlannedIds"]]
        for interaction in bundle["interactions"]:
            auction_id = auction_ids[interaction["auctionId"]]
            evt_res = client.post(
                f"{config.gateway_url}/api/events",
                headers={
                    "Authorization": f"Bearer {tokens[interaction['userAccountKey']]}",
                    "Idempotency-Key": interaction["idempotencyKey"],
                },
                json={
                    "auctionId": auction_id,
                    "type": interaction["type"],
                    "occurredAt": _iso_utc(datetime.now(UTC) - timedelta(seconds=10)),
                },
            )
            if evt_res.status_code != 202:
                raise RuntimeError(f"Seed interaction failed: HTTP {evt_res.status_code}")
            interactions.append(
                {
                    "auctionId": auction_id,
                    "type": interaction["type"],
                    "eventId": evt_res.json()["eventId"],
                }
            )

    manifest = {
        "meta": bundle["meta"],
        "project": config.project,
        "gatewayUrl": config.gateway_url,
        "categories": created_categories,
        "products": created_products,
        "auctions": created_auctions,
        "benchmarkPoolAuctionIds": bench_ids,
        "interactions": interactions,
    }
    target_path = output_manifest or REPO_ROOT / ".local" / f"ai-integration-fixtures-{run_id}.json"
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="P09 isolated AI integration stack helpers")
    sub = parser.add_subparsers(dest="command", required=True)

    for name in ("check-stack", "seed-fixtures"):
        sub_parser = sub.add_parser(name)
        sub_parser.add_argument("--project", default=None)
        sub_parser.add_argument("--env-file", default=None)
        if name == "seed-fixtures":
            sub_parser.add_argument("--seed", type=int, default=42)
            sub_parser.add_argument("--manifest", default=None)

    args = parser.parse_args(argv)
    stack_config = load_integration_stack_config(args.project, args.env_file)
    if args.command == "check-stack":
        report = check_isolated_stack_health(stack_config)
        print(json.dumps(report, indent=2))
        return 0

    manifest_path = Path(args.manifest) if args.manifest else None
    manifest = seed_isolated_stack_fixtures(
        stack_config, seed=args.seed, output_manifest=manifest_path
    )
    summary = {
        "runId": manifest["meta"]["runId"],
        "pool": manifest["benchmarkPoolAuctionIds"],
    }
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
