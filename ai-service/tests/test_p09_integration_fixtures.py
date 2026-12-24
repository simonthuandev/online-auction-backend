"""Unit and opt-in stack readiness tests for P09 isolated stack and fixtures."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import create_engine, text

from app.config import sqlalchemy_database_url
from tests.integration_fixtures import (
    DEV_DEFAULT_PORTS,
    SEED_ACCOUNTS,
    build_integration_fixture_bundle,
    check_isolated_stack_health,
    generate_valid_bid_schedule,
    load_benchmark_config,
    load_integration_stack_config,
    seed_isolated_stack_fixtures,
    validate_benchmark_config,
    validate_event_envelope,
)


def _write_isolated_env(path: Path, **overrides: str) -> Path:
    values = {
        "POSTGRES_PORT": "15432",
        "REDIS_PORT": "16379",
        "RABBITMQ_PORT": "15673",
        "RABBITMQ_MANAGEMENT_PORT": "25672",
        "API_GATEWAY_PORT": "18080",
        "AUTH_PORT": "13001",
        "PRODUCT_PORT": "13002",
        "AUCTION_PORT": "13003",
        "ORDER_PORT": "13004",
        "PAYMENT_PORT": "13005",
        "NOTIFICATION_PORT": "13006",
        "AI_PORT": "18000",
        "PLATFORM_DEMO_ENABLED": "false",
        "AI_CONSUMER_ALLOW_DEMO": "false",
        "AI_DB_USER": "ai_app",
        "AI_DB_PASSWORD": "isolated-secret-password",
        "RABBITMQ_USER": "auction",
        "RABBITMQ_PASSWORD": "isolated-rmq-password",
        "SEED_PASSWORD": "isolated-seed-password",
        "PLATFORM_ADMIN_KEY": "isolated-admin-key",
    }
    values.update(overrides)
    path.write_text(
        "\n".join(f"{key}={value}" for key, value in values.items()) + "\n",
        encoding="utf-8",
    )
    return path


def test_load_config_matches_d01_contract_and_avoids_dev_ports() -> None:
    config = load_benchmark_config()
    validate_benchmark_config(config)

    assert config["workload"]["warmupRequests"] == 30
    assert config["workload"]["measuredRequestsPerRoute"] == 300
    assert config["workload"]["concurrency"] == 5

    rec = config["targets"]["recommendations"]
    assert rec["p95MaxMs"] == 500
    assert rec["reportErrorRate"] is True
    assert [route["path"] for route in rec["routes"]] == [
        "/api/recommendations/for-me",
        "/api/auctions/{sourceAuctionId}/similar",
    ]

    bid = config["targets"]["bidComparison"]
    assert bid["modes"] == ["ai_disabled", "ai_enabled"]
    assert bid["maxP95IncreasePct"] == 10.0
    assert bid["requireValidBids"] is True

    stack = config["stack"]
    assert stack["platformDemoEnabled"] is False
    assert stack["aiConsumerAllowDemo"] is False
    assert stack["resetVolumes"] is False
    assert set(stack["ports"].values()).isdisjoint(DEV_DEFAULT_PORTS)


def test_stack_config_rejects_personal_project_and_env_and_volume_reset(
    tmp_path: Path,
) -> None:
    env_file = _write_isolated_env(tmp_path / ".env.ai-integration")

    with pytest.raises(ValueError, match="PLATFORM_TEST_PROJECT"):
        load_integration_stack_config("online-auction", env_file)

    personal_env = _write_isolated_env(tmp_path / ".env")
    with pytest.raises(ValueError, match="personal .env"):
        load_integration_stack_config("auction-ai-verify", personal_env)

    demo_enabled_env = _write_isolated_env(
        tmp_path / ".env.demo-enabled",
        PLATFORM_DEMO_ENABLED="true",
    )
    with pytest.raises(ValueError, match="PLATFORM_DEMO_ENABLED=false"):
        load_integration_stack_config("auction-ai-verify", demo_enabled_env)

    wrong_db_env = _write_isolated_env(
        tmp_path / ".env.wrong-db",
        AI_DB_USER="",
        AI_DB_PASSWORD="",
        AI_DATABASE_URL="postgresql+psycopg://ai_app:pw@localhost:15432/auth_db",
    )
    with pytest.raises(ValueError, match="ai_db"):
        load_integration_stack_config("auction-ai-verify", wrong_db_env)

    stack_config = load_integration_stack_config("auction-ai-verify", env_file)
    for forbidden in ("-v", "--volumes", "reset"):
        with pytest.raises(ValueError, match="Forbidden"):
            stack_config.compose_cmd("down", forbidden)


def test_stack_config_loads_valid_isolated_env_and_builds_safe_compose_cmd(
    tmp_path: Path,
) -> None:
    env_file = _write_isolated_env(tmp_path / ".env.ai-integration")
    stack_config = load_integration_stack_config("auction-ai-verify", env_file)

    assert stack_config.gateway_url == "http://127.0.0.1:18080"
    assert stack_config.ai_direct_url == "http://127.0.0.1:18000"
    assert stack_config.ai_database_url.endswith(":15432/ai_db")
    assert stack_config.rabbitmq_url.endswith("@localhost:15673")
    assert stack_config.compose_cmd("up", "-d", "--build") == [
        "docker",
        "compose",
        "--env-file",
        str(env_file),
        "-p",
        "auction-ai-verify",
        "up",
        "-d",
        "--build",
    ]


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"API_GATEWAY_PORT": "8080"}, "dev default ports"),
        ({"API_GATEWAY_PORT": ""}, "must be explicit"),
        ({"AUTH_PORT": "18080"}, "Duplicate isolated port"),
        ({"AI_DATABASE_URL": "postgresql://test@localhost:5432/ai_db"}, "AI_DATABASE_URL"),
        ({"AI_DATABASE_URL": "postgresql://test@db.example.test:15432/ai_db"}, "AI_DATABASE_URL"),
        ({"RABBITMQ_URL": "amqp://test@localhost:5672"}, "RABBITMQ_URL"),
    ],
)
def test_stack_config_rejects_nonisolated_endpoints(
    tmp_path: Path, overrides: dict[str, str], message: str
) -> None:
    env_file = _write_isolated_env(tmp_path / ".env.ai-integration", **overrides)
    with pytest.raises(ValueError, match=message):
        load_integration_stack_config("auction-ai-verify", env_file)


def test_fixture_bundle_is_deterministic_and_schema_valid() -> None:
    ref_now = datetime(2026, 12, 24, 9, 0, 0, tzinfo=UTC)
    bundle_a = build_integration_fixture_bundle(seed=42, now=ref_now)
    bundle_b = build_integration_fixture_bundle(seed=42, now=ref_now)

    assert json.dumps(bundle_a, sort_keys=True) == json.dumps(bundle_b, sort_keys=True)
    assert len(bundle_a["bidBenchmarkPoolPlannedIds"]) == 5
    assert any(a["role"] == "pending_within_24h" for a in bundle_a["auctions"])
    assert any(p.get("legacyNullAuctionCategory") for p in bundle_a["products"])

    for key in ("auctionStarted", "bidPlaced", "auctionEnded", "fraudFlagged"):
        validate_event_envelope(bundle_a["events"][key])


def test_valid_bid_schedule_alternates_bidders_and_monotonically_increases() -> None:
    config = load_benchmark_config()
    total_bids = (
        config["workload"]["warmupRequests"] + config["workload"]["measuredRequestsPerRoute"]
    )
    pool_ids = [f"00000000-0000-4000-8000-00000000000{i}" for i in range(1, 6)]

    schedule = generate_valid_bid_schedule(
        pool_ids,
        total_requests=total_bids,
        starting_price=100_000,
        bid_increment=10_000,
        seed=42,
    )

    assert len(schedule) == 330
    assert len({entry["idempotencyKey"] for entry in schedule}) == 330

    per_auction: dict[str, list[dict[str, Any]]] = {aid: [] for aid in pool_ids}
    for entry in schedule:
        per_auction[entry["auctionId"]].append(entry)

    for auction_id, entries in per_auction.items():
        assert len(entries) == 66, f"Expected balanced bids for {auction_id}"
        for idx, entry in enumerate(entries):
            expected_amount = 100_000 + idx * 10_000
            assert int(entry["amount"]) == expected_amount
            if idx > 0:
                assert entry["bidderId"] != entries[idx - 1]["bidderId"]


@pytest.mark.integration
@pytest.mark.skipif(
    os.environ.get("AI_INTEGRATION_STACK_READY") != "true"
    or not os.environ.get("PLATFORM_TEST_PROJECT")
    or not os.environ.get("PLATFORM_ENV_FILE"),
    reason="set AI_INTEGRATION_STACK_READY=true, PLATFORM_TEST_PROJECT, and PLATFORM_ENV_FILE",
)
def test_isolated_integration_stack_readiness_and_auth() -> None:
    stack_config = load_integration_stack_config()
    health = check_isolated_stack_health(stack_config)
    assert health["demoProbeDisabled"] is True
    assert health["aiReadyz"]["status"] in {"ready", "ok"}

    with httpx.Client(timeout=5.0) as client:
        for account_key in ("admin", "bidder"):
            res = client.post(
                f"{stack_config.gateway_url}/api/auth/login",
                json={
                    "email": SEED_ACCOUNTS[account_key]["email"],
                    "password": stack_config.seed_password,
                },
            )
            assert res.status_code == 200
            body = res.json()
            assert body.get("accessToken")


@pytest.mark.integration
@pytest.mark.skipif(
    os.environ.get("AI_INTEGRATION_STACK_READY") != "true"
    or not os.environ.get("PLATFORM_TEST_PROJECT")
    or not os.environ.get("PLATFORM_ENV_FILE"),
    reason="set AI_INTEGRATION_STACK_READY=true, PLATFORM_TEST_PROJECT, and PLATFORM_ENV_FILE",
)
def test_seed_same_seed_twice_creates_fresh_auctions_and_interactions(tmp_path: Path) -> None:
    config = load_integration_stack_config()
    first = seed_isolated_stack_fixtures(config, seed=42, output_manifest=tmp_path / "first.json")
    second = seed_isolated_stack_fixtures(config, seed=42, output_manifest=tmp_path / "second.json")
    assert first["meta"]["runId"] != second["meta"]["runId"]
    assert set(first["benchmarkPoolAuctionIds"]).isdisjoint(second["benchmarkPoolAuctionIds"])
    assert set(first["categories"].values()).isdisjoint(second["categories"].values())
    assert set(first["products"].values()).isdisjoint(second["products"].values())

    engine = create_engine(
        sqlalchemy_database_url(config.ai_database_url),
        connect_args={"connect_timeout": 5},
    )
    try:
        with engine.connect() as connection:
            for manifest in (first, second):
                assert manifest["meta"]["seed"] == 42
                assert len(set(manifest["benchmarkPoolAuctionIds"])) == 5
                active = {
                    row["id"] for row in manifest["auctions"].values() if row["status"] == "ACTIVE"
                }
                assert set(manifest["benchmarkPoolAuctionIds"]) <= active
                pending = manifest["auctions"]["pending_within_24h"]
                assert pending["status"] == "PENDING"
                assert (
                    0
                    < (
                        datetime.fromisoformat(pending["startTime"]) - datetime.now(UTC)
                    ).total_seconds()
                    <= 86400
                )
                assert {item["type"] for item in manifest["interactions"]} == {"view", "watch"}
                for item in manifest["interactions"]:
                    row = connection.execute(
                        text('SELECT "auctionId", "type" FROM "Interaction" WHERE "eventId" = :id'),
                        {"id": item["eventId"]},
                    ).one()
                    assert (str(row[0]), row[1]) == (item["auctionId"], item["type"])
    finally:
        engine.dispose()
