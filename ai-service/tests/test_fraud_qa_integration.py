"""Independent QA Phase 2 integration tests for Groups F, G, I, and E2E on live stack."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from dotenv import dotenv_values
from sqlalchemy import create_engine, text

from app.config import sqlalchemy_database_url
from tests.integration_fixtures import (
    SEED_ACCOUNTS,
    _iso_utc,
    _login_user,
    _wait_for_auction_status,
    load_integration_stack_config,
)
from tests.tp02_latency_runner import wait_for_ai_ready

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("AI_INTEGRATION_STACK_READY") != "true"
        or not os.environ.get("PLATFORM_TEST_PROJECT")
        or not os.environ.get("PLATFORM_ENV_FILE"),
        reason="set AI_INTEGRATION_STACK_READY=true, PLATFORM_TEST_PROJECT, and PLATFORM_ENV_FILE",
    ),
]


def _internal_notification_key() -> str:
    env_path = os.environ["PLATFORM_ENV_FILE"]
    values = dotenv_values(env_path)
    key = (values.get("INTERNAL_NOTIFICATION_KEY") or "").strip().replace("\r", "")
    assert key, "INTERNAL_NOTIFICATION_KEY must be set in PLATFORM_ENV_FILE"
    return key


def test_internal_admin_recipients_route_and_gateway_block() -> None:
    config = load_integration_stack_config()
    internal_key = _internal_notification_key()

    with httpx.Client(timeout=10.0) as client:
        # Must NOT be reachable through KrakenD gateway (port 18080)
        gw_res = client.get(
            f"{config.gateway_url}/internal/auth/notification/admin-recipients",
            headers={"x-service-key": internal_key},
        )
        assert gw_res.status_code in (401, 403, 404), gw_res.text

        # Direct auth-service without internal key must be rejected
        no_key = client.get(
            f"{config.auth_direct_url}/internal/auth/notification/admin-recipients",
        )
        assert no_key.status_code in (401, 403), no_key.text

        # Direct auth-service with valid internal key returns active admin UUIDs
        ok = client.get(
            f"{config.auth_direct_url}/internal/auth/notification/admin-recipients",
            headers={"x-service-key": internal_key},
        )
        assert ok.status_code == 200, ok.text
        data = ok.json()
        user_ids = data.get("userIds") or [item.get("id") for item in data.get("items", [])]
        assert SEED_ACCOUNTS["admin"]["id"] in user_ids
        assert SEED_ACCOUNTS["seller"]["id"] not in user_ids
        assert SEED_ACCOUNTS["bidder"]["id"] not in user_ids


def test_fraud_admin_api_validation_and_rbac_via_gateway_and_direct() -> None:
    config = load_integration_stack_config()
    with httpx.Client(timeout=10.0) as client:
        admin_token = _login_user(
            client, config.gateway_url, SEED_ACCOUNTS["admin"]["email"], config.seed_password
        )["accessToken"]
        seller_token = _login_user(
            client, config.gateway_url, SEED_ACCOUNTS["seller"]["email"], config.seed_password
        )["accessToken"]
        bidder_token = _login_user(
            client, config.gateway_url, SEED_ACCOUNTS["bidder"]["email"], config.seed_password
        )["accessToken"]

        for base_url in (config.gateway_url, config.ai_direct_url):
            # Unauthenticated / invalid token -> 401
            assert client.get(f"{base_url}/api/admin/fraud/cases").status_code == 401
            assert (
                client.get(
                    f"{base_url}/api/admin/fraud/cases",
                    headers={"Authorization": "Bearer invalid.jwt.token"},
                ).status_code
                == 401
            )
            # USER / SELLER with spoofed x-user-id -> 403
            for tok in (seller_token, bidder_token):
                res = client.get(
                    f"{base_url}/api/admin/fraud/cases",
                    headers={
                        "Authorization": f"Bearer {tok}",
                        "x-user-id": SEED_ACCOUNTS["admin"]["id"],
                    },
                )
                assert res.status_code == 403, f"{base_url}: {res.status_code} {res.text}"

        # /stats must not be swallowed by /{id}
        stats_res = client.get(
            f"{config.gateway_url}/api/admin/fraud/cases/stats",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert stats_res.status_code == 200, stats_res.text
        stats = stats_res.json()
        assert {"pending", "confirmed", "dismissed"}.issubset(stats.keys())

        # Invalid status -> 400
        bad_status = client.get(
            f"{config.gateway_url}/api/admin/fraud/cases?status=INVALID",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert bad_status.status_code == 400, bad_status.text

        # Invalid UUID -> 400
        bad_uuid = client.get(
            f"{config.gateway_url}/api/admin/fraud/cases/not-a-uuid",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert bad_uuid.status_code == 400, bad_uuid.text

        # Non-existent UUID -> 404
        not_found = client.get(
            f"{config.gateway_url}/api/admin/fraud/cases/{uuid4()}",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert not_found.status_code == 404, not_found.text


def test_fraud_ai_outage_bid_and_backlog_recovery_no_duplicate() -> None:
    if shutil.which("docker") is None:
        pytest.skip("docker binary unavailable")

    config = load_integration_stack_config()

    with httpx.Client(timeout=15.0) as client:
        admin_token = _login_user(
            client, config.gateway_url, SEED_ACCOUNTS["admin"]["email"], config.seed_password
        )["accessToken"]
        cat_res = client.post(
            f"{config.gateway_url}/api/categories",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"name": f"QA Outage Cat {uuid4().hex[:8]}", "description": "QA outage test"},
        )
        assert cat_res.status_code == 201, cat_res.text
        category_id = str(cat_res.json()["id"])
        seller_token = _login_user(
            client, config.gateway_url, SEED_ACCOUNTS["seller"]["email"], config.seed_password
        )["accessToken"]
        bidder_token = _login_user(
            client, config.gateway_url, SEED_ACCOUNTS["bidder"]["email"], config.seed_password
        )["accessToken"]
        bidder2_token = _login_user(
            client, config.gateway_url, SEED_ACCOUNTS["bidder2"]["email"], config.seed_password
        )["accessToken"]

        prod_res = client.post(
            f"{config.gateway_url}/api/products",
            headers={"Authorization": f"Bearer {seller_token}"},
            json={
                "categoryId": category_id,
                "title": f"QA Outage Product {uuid4().hex[:8]}",
                "description": "QA outage test fixture.",
                "condition": "LIKE_NEW",
                "images": [
                    {"url": f"https://cdn.example.test/qa/{uuid4().hex}.jpg", "isPrimary": True}
                ],
            },
        )
        assert prod_res.status_code == 201, prod_res.text
        product_id = str(prod_res.json()["id"])
        assert (
            client.patch(
                f"{config.gateway_url}/api/products/{product_id}",
                headers={"Authorization": f"Bearer {seller_token}"},
                json={"status": "READY"},
            ).status_code
            == 200
        )

        now = datetime.now(UTC)
        auc_res = client.post(
            f"{config.gateway_url}/api/auctions",
            headers={
                "Authorization": f"Bearer {seller_token}",
                "Idempotency-Key": f"qa-outage-auc-{uuid4()}",
            },
            json={
                "productId": product_id,
                "startingPrice": "100000",
                "bidIncrement": "10000",
                "startTime": _iso_utc(now + timedelta(seconds=3)),
                "endTime": _iso_utc(now + timedelta(seconds=60)),
            },
        )
        assert auc_res.status_code in (201, 202), auc_res.text
        auction_id = str(auc_res.json()["id"])
        _wait_for_auction_status(
            client, config.gateway_url, auction_id, "ACTIVE", timeout_seconds=30.0
        )

        try:
            subprocess.run(config.compose_cmd("stop", "ai-service"), check=True)
            for idx, (tok, amount) in enumerate(
                ((bidder_token, "100000"), (bidder2_token, "110000"), (bidder_token, "120000"))
            ):
                bid_res = client.post(
                    f"{config.gateway_url}/api/auctions/{auction_id}/bids",
                    headers={
                        "Authorization": f"Bearer {tok}",
                        "Idempotency-Key": f"qa-outage-bid-{uuid4()}-{idx}",
                    },
                    json={"amount": amount},
                )
                assert bid_res.status_code == 201, bid_res.text
        finally:
            subprocess.run(config.compose_cmd("start", "ai-service"), check=True)

        wait_for_ai_ready(config, timeout_seconds=60.0, settle_seconds=1.0)
        engine = create_engine(
            sqlalchemy_database_url(config.ai_database_url),
            connect_args={"connect_timeout": 5},
        )
        try:
            deadline = time.monotonic() + 45.0
            score_count = 0
            while time.monotonic() < deadline:
                with engine.connect() as conn:
                    score_count = int(
                        conn.execute(
                            text(
                                'SELECT COUNT(*) FROM "FraudScore" '
                                "WHERE \"auctionId\" = :aid AND stage = 'realtime'"
                            ),
                            {"aid": auction_id},
                        ).scalar_one()
                    )
                if score_count >= 3:
                    break
                time.sleep(0.5)
            assert score_count == 3, (
                f"Expected exactly 3 realtime FraudScore rows, got {score_count}"
            )
            # Brief settle to confirm no duplicate scores appear
            time.sleep(2.0)
            with engine.connect() as conn:
                final_count = int(
                    conn.execute(
                        text(
                            'SELECT COUNT(*) FROM "FraudScore" '
                            "WHERE \"auctionId\" = :aid AND stage = 'realtime'"
                        ),
                        {"aid": auction_id},
                    ).scalar_one()
                )
            assert final_count == 3
        finally:
            engine.dispose()


def test_fraud_e2e_bidder_not_locked_and_non_admin_no_alert() -> None:
    config = load_integration_stack_config()

    with httpx.Client(timeout=15.0) as client:
        admin_token = _login_user(
            client, config.gateway_url, SEED_ACCOUNTS["admin"]["email"], config.seed_password
        )["accessToken"]
        seller_token = _login_user(
            client, config.gateway_url, SEED_ACCOUNTS["seller"]["email"], config.seed_password
        )["accessToken"]
        bidder_token = _login_user(
            client, config.gateway_url, SEED_ACCOUNTS["bidder"]["email"], config.seed_password
        )["accessToken"]

        # Verify at least one CONFIRMED case exists and non-admins do not get FRAUD_ALERT
        confirmed_res = client.get(
            f"{config.gateway_url}/api/admin/fraud/cases?status=CONFIRMED&page=1&pageSize=5",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert confirmed_res.status_code == 200, confirmed_res.text
        confirmed_items = confirmed_res.json().get("items", [])
        assert confirmed_items, "Expected at least one CONFIRMED fraud case"

        for non_admin_tok in (seller_token, bidder_token):
            nres = client.get(
                f"{config.gateway_url}/api/notifications?page=1&pageSize=50",
                headers={"Authorization": f"Bearer {non_admin_tok}"},
            )
            assert nres.status_code == 200, nres.text
            leaked = [i for i in nres.json().get("items", []) if i.get("type") == "FRAUD_ALERT"]
            assert not leaked, "Non-admin received FRAUD_ALERT"

        # Bidder (and confirmed suspect) must NOT be locked: bidder can login & bid on a new auction
        cat_res = client.post(
            f"{config.gateway_url}/api/categories",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"name": f"QA Post-Confirm {uuid4().hex[:8]}", "description": "Verify not locked"},
        )
        assert cat_res.status_code == 201, cat_res.text
        category_id = str(cat_res.json()["id"])

        prod2_res = client.post(
            f"{config.gateway_url}/api/products",
            headers={"Authorization": f"Bearer {seller_token}"},
            json={
                "categoryId": category_id,
                "title": f"QA Post-Confirm Product {uuid4().hex[:8]}",
                "description": "Verify bidder not locked.",
                "condition": "LIKE_NEW",
                "images": [
                    {"url": f"https://cdn.example.test/qa/{uuid4().hex}.jpg", "isPrimary": True}
                ],
            },
        )
        assert prod2_res.status_code == 201, prod2_res.text
        prod2_id = str(prod2_res.json()["id"])
        assert (
            client.patch(
                f"{config.gateway_url}/api/products/{prod2_id}",
                headers={"Authorization": f"Bearer {seller_token}"},
                json={"status": "READY"},
            ).status_code
            == 200
        )
        now2 = datetime.now(UTC)
        auc2_res = client.post(
            f"{config.gateway_url}/api/auctions",
            headers={
                "Authorization": f"Bearer {seller_token}",
                "Idempotency-Key": f"qa-post-confirm-{uuid4()}",
            },
            json={
                "productId": prod2_id,
                "startingPrice": "100000",
                "bidIncrement": "10000",
                "startTime": _iso_utc(now2 + timedelta(seconds=3)),
                "endTime": _iso_utc(now2 + timedelta(seconds=30)),
            },
        )
        assert auc2_res.status_code in (201, 202), auc2_res.text
        auc2_id = str(auc2_res.json()["id"])
        _wait_for_auction_status(
            client, config.gateway_url, auc2_id, "ACTIVE", timeout_seconds=30.0
        )
        bid2_res = client.post(
            f"{config.gateway_url}/api/auctions/{auc2_id}/bids",
            headers={
                "Authorization": f"Bearer {bidder_token}",
                "Idempotency-Key": f"qa-post-confirm-bid-{uuid4()}",
            },
            json={"amount": "100000"},
        )
        assert bid2_res.status_code == 201, bid2_res.text
