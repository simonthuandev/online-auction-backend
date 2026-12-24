"""Full E2E gateway, JWT/RBAC, fraud alert->review, recommend, and outage/fallback tests."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import threading
import time
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import create_engine, text

from app.config import sqlalchemy_database_url
from tests.integration_fixtures import (
    SEED_ACCOUNTS,
    IntegrationStackConfig,
    _iso_utc,
    _login_user,
    _wait_for_auction_status,
    load_integration_stack_config,
    seed_isolated_stack_fixtures,
)
from tests.tp02_latency_runner import fetch_recommendations_with_fallback, wait_for_ai_ready

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("AI_INTEGRATION_STACK_READY") != "true"
        or not os.environ.get("PLATFORM_TEST_PROJECT")
        or not os.environ.get("PLATFORM_ENV_FILE"),
        reason="set AI_INTEGRATION_STACK_READY=true, PLATFORM_TEST_PROJECT, and PLATFORM_ENV_FILE",
    ),
]


def _login_tokens(
    client: httpx.Client,
    config: IntegrationStackConfig,
) -> dict[str, dict[str, str]]:
    tokens: dict[str, dict[str, str]] = {}
    for key, account in SEED_ACCOUNTS.items():
        tokens[key] = _login_user(
            client,
            config.gateway_url,
            account["email"],
            config.seed_password,
        )
    return tokens


def _create_ready_product(
    client: httpx.Client,
    config: IntegrationStackConfig,
    seller_token: str,
    category_id: str,
    title: str,
) -> str:
    prod_res = client.post(
        f"{config.gateway_url}/api/products",
        headers={"Authorization": f"Bearer {seller_token}"},
        json={
            "categoryId": category_id,
            "title": title,
            "description": "T-P02 E2E integration product fixture.",
            "condition": "LIKE_NEW",
            "images": [
                {
                    "url": f"https://cdn.example.test/tp02/{uuid4().hex}.jpg",
                    "isPrimary": True,
                }
            ],
        },
    )
    assert prod_res.status_code == 201, prod_res.text
    product_id = str(prod_res.json()["id"])

    patch_res = client.patch(
        f"{config.gateway_url}/api/products/{product_id}",
        headers={"Authorization": f"Bearer {seller_token}"},
        json={"status": "READY"},
    )
    assert patch_res.status_code == 200, patch_res.text
    return product_id


def _create_auction(
    client: httpx.Client,
    config: IntegrationStackConfig,
    seller_token: str,
    *,
    product_id: str,
    start_time: datetime,
    end_time: datetime,
    starting_price: str = "100000",
    bid_increment: str = "10000",
) -> str:
    auc_res = client.post(
        f"{config.gateway_url}/api/auctions",
        headers={
            "Authorization": f"Bearer {seller_token}",
            "Idempotency-Key": f"tp02-{uuid4()}",
        },
        json={
            "productId": product_id,
            "startingPrice": starting_price,
            "bidIncrement": bid_increment,
            "startTime": _iso_utc(start_time),
            "endTime": _iso_utc(end_time),
        },
    )
    assert auc_res.status_code in {201, 202}, auc_res.text
    return str(auc_res.json()["id"])


def test_gateway_and_direct_jwt_rbac() -> None:
    config = load_integration_stack_config()
    with httpx.Client(timeout=10.0) as client:
        tokens = _login_tokens(client, config)
        sample_id = str(uuid4())

        health_res = client.get(f"{config.gateway_url}/api/ai/health")
        assert health_res.status_code == 200

        user_access = tokens["bidder"]["accessToken"]
        user_refresh = tokens["bidder"]["refreshToken"]
        seller_access = tokens["seller"]["accessToken"]
        admin_access = tokens["admin"]["accessToken"]
        tampered = f"{user_access[:-4]}abcd"

        for base_url in (config.gateway_url, config.ai_direct_url):
            # Missing / invalid / refresh token -> 401
            for method, path, body in (
                ("GET", "/api/recommendations/for-me", None),
                ("GET", f"/api/auctions/{sample_id}/similar", None),
                ("GET", "/api/admin/fraud/cases", None),
                ("GET", "/api/admin/fraud/cases/stats", None),
                (
                    "POST",
                    "/api/events",
                    {
                        "auctionId": sample_id,
                        "type": "view",
                        "occurredAt": _iso_utc(datetime.now(UTC) - timedelta(seconds=5)),
                    },
                ),
            ):
                extra_headers = (
                    {"Idempotency-Key": f"tp02-auth-{uuid4()}"} if method == "POST" else {}
                )
                no_auth = client.request(
                    method, f"{base_url}{path}", headers=extra_headers, json=body
                )
                assert no_auth.status_code == 401, f"{base_url}{path} missing token"

                bad_auth = client.request(
                    method,
                    f"{base_url}{path}",
                    headers={"Authorization": f"Bearer {tampered}", **extra_headers},
                    json=body,
                )
                assert bad_auth.status_code == 401, f"{base_url}{path} tampered token"

                ref_auth = client.request(
                    method,
                    f"{base_url}{path}",
                    headers={"Authorization": f"Bearer {user_refresh}", **extra_headers},
                    json=body,
                )
                assert ref_auth.status_code == 401, f"{base_url}{path} refresh token"

            # Role enforcement -> 403
            assert (
                client.get(
                    f"{base_url}/api/admin/fraud/cases",
                    headers={"Authorization": f"Bearer {user_access}"},
                ).status_code
                == 403
            )
            assert (
                client.get(
                    f"{base_url}/api/admin/fraud/cases/stats",
                    headers={"Authorization": f"Bearer {user_access}"},
                ).status_code
                == 403
            )
            assert (
                client.get(
                    f"{base_url}/api/recommendations/for-me",
                    headers={"Authorization": f"Bearer {seller_access}"},
                ).status_code
                == 403
            )
            assert (
                client.get(
                    f"{base_url}/api/recommendations/for-me",
                    headers={"Authorization": f"Bearer {admin_access}"},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    f"{base_url}/api/events",
                    headers={
                        "Authorization": f"Bearer {admin_access}",
                        "Idempotency-Key": f"tp02-role-{uuid4()}",
                    },
                    json={
                        "auctionId": sample_id,
                        "type": "view",
                        "occurredAt": _iso_utc(datetime.now(UTC) - timedelta(seconds=5)),
                    },
                ).status_code
                == 403
            )

            # Authorized requests -> 200
            assert (
                client.get(
                    f"{base_url}/api/recommendations/for-me",
                    headers={"Authorization": f"Bearer {user_access}"},
                ).status_code
                == 200
            )
            assert (
                client.get(
                    f"{base_url}/api/admin/fraud/cases",
                    headers={"Authorization": f"Bearer {admin_access}"},
                ).status_code
                == 200
            )
            assert (
                client.get(
                    f"{base_url}/api/admin/fraud/cases/stats",
                    headers={"Authorization": f"Bearer {admin_access}"},
                ).status_code
                == 200
            )


def test_recommendations_for_me_and_similar_via_gateway() -> None:
    config = load_integration_stack_config()
    manifest = seed_isolated_stack_fixtures(config, seed=42)
    source_id = str(manifest["benchmarkPoolAuctionIds"][0])

    with httpx.Client(timeout=10.0) as client:
        bidder_token = _login_tokens(client, config)["bidder"]["accessToken"]
        headers = {"Authorization": f"Bearer {bidder_token}"}

        # POST /api/events idempotency (202) and conflict (409)
        evt_key = f"tp02-evt-{uuid4()}"
        evt_payload = {
            "auctionId": source_id,
            "type": "watch",
            "occurredAt": _iso_utc(datetime.now(UTC) - timedelta(seconds=10)),
        }
        r1 = client.post(
            f"{config.gateway_url}/api/events",
            headers={**headers, "Idempotency-Key": evt_key},
            json=evt_payload,
        )
        assert r1.status_code == 202, r1.text
        r2 = client.post(
            f"{config.gateway_url}/api/events",
            headers={**headers, "Idempotency-Key": evt_key},
            json=evt_payload,
        )
        assert r2.status_code == 202
        assert r2.json()["eventId"] == r1.json()["eventId"]

        conflict_res = client.post(
            f"{config.gateway_url}/api/events",
            headers={**headers, "Idempotency-Key": evt_key},
            json={**evt_payload, "type": "view"},
        )
        assert conflict_res.status_code == 409

        # Wait briefly so background enrichment settles any new projections
        time.sleep(1.0)

        for_me_res = client.get(
            f"{config.gateway_url}/api/recommendations/for-me",
            headers=headers,
            params={"limit": 10},
        )
        assert for_me_res.status_code == 200, for_me_res.text
        for_me_body = for_me_res.json()
        assert for_me_body["source"] in {"hybrid", "cold_start", "fallback"}
        assert isinstance(for_me_body["items"], list)
        assert len(for_me_body["items"]) <= 10
        for item in for_me_body["items"]:
            assert 0.0 <= float(item["score"]) <= 1.0

        similar_res = client.get(
            f"{config.gateway_url}/api/auctions/{source_id}/similar",
            headers=headers,
            params={"limit": 10},
        )
        assert similar_res.status_code == 200, similar_res.text
        similar_body = similar_res.json()
        assert similar_body["source"] in {"content", "fallback"}
        similar_ids = [item["auctionId"] for item in similar_body["items"]]
        assert source_id not in similar_ids
        assert len(similar_ids) <= 10
        for item in similar_body["items"]:
            assert 0.0 <= float(item["score"]) <= 1.0

        # Contract validation errors: 400 on bad limit / UUID; 404 on unknown auction
        assert (
            client.get(
                f"{config.gateway_url}/api/recommendations/for-me",
                headers=headers,
                params={"limit": 0},
            ).status_code
            == 400
        )
        assert (
            client.get(
                f"{config.gateway_url}/api/recommendations/for-me",
                headers=headers,
                params={"limit": 51},
            ).status_code
            == 400
        )
        assert (
            client.get(
                f"{config.gateway_url}/api/auctions/not-a-uuid/similar",
                headers=headers,
            ).status_code
            == 400
        )
        assert (
            client.get(
                f"{config.gateway_url}/api/auctions/{uuid4()}/similar",
                headers=headers,
            ).status_code
            == 404
        )


def test_e2e_bid_to_fraud_alert_and_admin_review() -> None:
    config = load_integration_stack_config()
    engine = create_engine(
        sqlalchemy_database_url(config.ai_database_url),
        connect_args={"connect_timeout": 5},
    )
    try:
        with httpx.Client(timeout=15.0) as client:
            tokens = _login_tokens(client, config)
            admin_token = tokens["admin"]["accessToken"]
            seller_token = tokens["seller"]["accessToken"]
            bidder2_token = tokens["bidder2"]["accessToken"]

            # Fresh bidder guarantees clean history (5/5 with seller -> bidder_tendency = 1.0)
            suspect_email = f"tp02-suspect-{uuid4().hex[:8]}@auction.test"
            reg_res = client.post(
                f"{config.gateway_url}/api/auth/register",
                json={
                    "email": suspect_email,
                    "password": config.seed_password,
                    "name": "TP02 Suspect Bidder",
                },
            )
            assert reg_res.status_code == 201, reg_res.text
            suspect_id = str(reg_res.json()["id"])
            suspect_token = _login_user(
                client, config.gateway_url, suspect_email, config.seed_password
            )["accessToken"]

            cat_res = client.post(
                f"{config.gateway_url}/api/categories",
                headers={"Authorization": f"Bearer {admin_token}"},
                json={"name": f"TP02 Fraud {uuid4().hex[:8]}", "description": "E2E fraud check"},
            )
            assert cat_res.status_code == 201, cat_res.text
            category_id = str(cat_res.json()["id"])

            # Step A: 5 short-lived auctions -> ENDED so bidder_tendency support (>= 5) is met
            hist_product_ids = [
                _create_ready_product(
                    client,
                    config,
                    seller_token,
                    category_id,
                    f"TP02 Hist Item {idx}-{uuid4().hex[:6]}",
                )
                for idx in range(5)
            ]
            now = datetime.now(UTC)
            hist_auction_ids = [
                _create_auction(
                    client,
                    config,
                    seller_token,
                    product_id=pid,
                    start_time=now + timedelta(seconds=4),
                    end_time=now + timedelta(seconds=20),
                )
                for pid in hist_product_ids
            ]
            for aid in hist_auction_ids:
                _wait_for_auction_status(
                    client, config.gateway_url, aid, {"ACTIVE"}, timeout_seconds=35.0
                )
                b1 = client.post(
                    f"{config.gateway_url}/api/auctions/{aid}/bids",
                    headers={
                        "Authorization": f"Bearer {suspect_token}",
                        "Idempotency-Key": f"tp02-h1-{aid}",
                    },
                    json={"amount": "100000"},
                )
                assert b1.status_code == 201, b1.text
                b2 = client.post(
                    f"{config.gateway_url}/api/auctions/{aid}/bids",
                    headers={
                        "Authorization": f"Bearer {bidder2_token}",
                        "Idempotency-Key": f"tp02-h2-{aid}",
                    },
                    json={"amount": "110000"},
                )
                assert b2.status_code == 201, b2.text

            for aid in hist_auction_ids:
                _wait_for_auction_status(
                    client, config.gateway_url, aid, {"ENDED"}, timeout_seconds=45.0
                )

            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline:
                with engine.connect() as conn:
                    ended_count = int(
                        conn.execute(
                            text(
                                'SELECT COUNT(*) FROM "AuctionProjection" '
                                "WHERE \"auctionId\" = ANY(:ids) AND status = 'ENDED' "
                                'AND "endedAt" IS NOT NULL'
                            ),
                            {"ids": hist_auction_ids},
                        ).scalar_one()
                    )
                if ended_count == 5:
                    break
                time.sleep(0.3)
            else:
                raise AssertionError("Historical auctions did not finish projecting ENDED in ai_db")

            # Step B: 6th auction with >= 6 bids and suspect having >= 50% share (4 / 7 = 0.571)
            target_product_id = _create_ready_product(
                client,
                config,
                seller_token,
                category_id,
                f"TP02 Target Item {uuid4().hex[:6]}",
            )
            now2 = datetime.now(UTC)
            target_auction_id = _create_auction(
                client,
                config,
                seller_token,
                product_id=target_product_id,
                start_time=now2 + timedelta(seconds=4),
                end_time=now2 + timedelta(seconds=24),
            )
            _wait_for_auction_status(
                client, config.gateway_url, target_auction_id, {"ACTIVE"}, timeout_seconds=35.0
            )

            bid_turns = (
                ("suspect", suspect_token, "100000"),
                ("bidder2", bidder2_token, "110000"),
                ("suspect", suspect_token, "120000"),
                ("bidder2", bidder2_token, "130000"),
                ("suspect", suspect_token, "140000"),
                ("bidder2", bidder2_token, "150000"),
                ("suspect", suspect_token, "160000"),
            )
            for idx, (who, tok, amount) in enumerate(bid_turns):
                bid_res = client.post(
                    f"{config.gateway_url}/api/auctions/{target_auction_id}/bids",
                    headers={
                        "Authorization": f"Bearer {tok}",
                        "Idempotency-Key": f"tp02-target-{target_auction_id}-{idx}-{who}",
                    },
                    json={"amount": amount},
                )
                assert bid_res.status_code == 201, bid_res.text

            _wait_for_auction_status(
                client, config.gateway_url, target_auction_id, {"ENDED"}, timeout_seconds=45.0
            )

            # Step C: Admin discovers FraudCase + FRAUD_ALERT notification -> reviews CONFIRMED
            matched_case: dict[str, Any] | None = None
            case_deadline = time.monotonic() + 30.0
            while time.monotonic() < case_deadline:
                list_res = client.get(
                    f"{config.gateway_url}/api/admin/fraud/cases",
                    headers={"Authorization": f"Bearer {admin_token}"},
                    params={"status": "PENDING", "page": 1, "pageSize": 100},
                )
                assert list_res.status_code == 200, list_res.text
                for item in list_res.json()["items"]:
                    if item["auctionId"] == target_auction_id and item["bidderId"] == suspect_id:
                        matched_case = item
                        break
                if matched_case is not None:
                    break
                time.sleep(0.4)
            assert matched_case is not None, (
                "Expected FraudCase for suspect bidder after auction.ended"
            )

            case_id = str(matched_case["id"])
            detail_res = client.get(
                f"{config.gateway_url}/api/admin/fraud/cases/{case_id}",
                headers={"Authorization": f"Bearer {admin_token}"},
            )
            assert detail_res.status_code == 200, detail_res.text
            detail = detail_res.json()
            assert detail["status"] == "PENDING"
            assert detail["stage"] == "post_auction"
            assert float(detail["score"]) >= 2.0 / 3.0 - 1e-6
            assert "high_seller_concentration" in detail["reasons"]
            assert "high_bidding_ratio" in detail["reasons"]
            assert detail["reviewedBy"] is None
            assert detail["reviewedAt"] is None
            assert detail["note"] is None

            # Notification FRAUD_ALERT for ADMIN via RabbitMQ -> Auth -> notification_db
            fraud_alert: dict[str, Any] | None = None
            notif_deadline = time.monotonic() + 25.0
            while time.monotonic() < notif_deadline:
                notif_res = client.get(
                    f"{config.gateway_url}/api/notifications",
                    headers={"Authorization": f"Bearer {admin_token}"},
                    params={"page": 1, "pageSize": 50},
                )
                assert notif_res.status_code == 200, notif_res.text
                for notif in notif_res.json()["items"]:
                    if (
                        notif.get("type") == "FRAUD_ALERT"
                        and (notif.get("metadata") or {}).get("caseId") == case_id
                    ):
                        fraud_alert = notif
                        break
                if fraud_alert is not None:
                    break
                time.sleep(0.4)
            assert fraud_alert is not None, f"Expected FRAUD_ALERT notification for case {case_id}"
            assert fraud_alert["userId"] == SEED_ACCOUNTS["admin"]["id"]
            assert set(fraud_alert["metadata"].keys()) == {"caseId"}

            stats_before = client.get(
                f"{config.gateway_url}/api/admin/fraud/cases/stats",
                headers={"Authorization": f"Bearer {admin_token}"},
            ).json()

            review_body = {
                "status": "CONFIRMED",
                "note": "T-P02 E2E verified shill bidding",
            }
            patch_res = client.patch(
                f"{config.gateway_url}/api/admin/fraud/cases/{case_id}",
                headers={"Authorization": f"Bearer {admin_token}"},
                json=review_body,
            )
            assert patch_res.status_code == 200, patch_res.text
            reviewed = patch_res.json()
            assert reviewed["status"] == "CONFIRMED"
            assert reviewed["reviewedBy"] == SEED_ACCOUNTS["admin"]["id"]
            assert reviewed["reviewedAt"] is not None
            assert reviewed["note"] == review_body["note"]

            # Idempotent repeat & conflicting decision check
            repeat_res = client.patch(
                f"{config.gateway_url}/api/admin/fraud/cases/{case_id}",
                headers={"Authorization": f"Bearer {admin_token}"},
                json=review_body,
            )
            assert repeat_res.status_code == 200
            conflict_res = client.patch(
                f"{config.gateway_url}/api/admin/fraud/cases/{case_id}",
                headers={"Authorization": f"Bearer {admin_token}"},
                json={"status": "DISMISSED", "note": "Conflicting decision"},
            )
            assert conflict_res.status_code == 409

            stats_after = client.get(
                f"{config.gateway_url}/api/admin/fraud/cases/stats",
                headers={"Authorization": f"Bearer {admin_token}"},
            ).json()
            assert stats_after["pending"] == stats_before["pending"] - 1
            assert stats_after["confirmed"] == stats_before["confirmed"] + 1
    finally:
        engine.dispose()


def test_timeout_fallback_against_live_gateway() -> None:
    config = load_integration_stack_config()
    manifest = seed_isolated_stack_fixtures(config, seed=42)
    source_id = str(manifest["benchmarkPoolAuctionIds"][0])

    with httpx.Client(timeout=10.0) as client:
        bidder_token = _login_tokens(client, config)["bidder"]["accessToken"]

    class _SlowAiHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            time.sleep(1.2)
            payload = b'{"items":[],"source":"hybrid"}'
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            try:
                self.wfile.write(payload)
            except BrokenPipeError:
                pass

        def log_message(self, format: str, *args: object) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), _SlowAiHandler)
    _, port = server.server_address[:2]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        slow_base_url = f"http://127.0.0.1:{port}"

        async def _verify() -> None:
            for_me = await fetch_recommendations_with_fallback(
                kind="for_me",
                user_id=SEED_ACCOUNTS["bidder"]["id"],
                token=bidder_token,
                ai_base_url=slow_base_url,
                gateway_url=config.gateway_url,
                timeout_ms=800,
            )
            assert for_me["fallback_used"] is True
            assert for_me["fallback_reason"] == "ai_timeout_800ms"
            assert for_me["source"] == "fallback"
            assert len(for_me["items"]) > 0

            similar = await fetch_recommendations_with_fallback(
                kind="similar",
                user_id=SEED_ACCOUNTS["bidder"]["id"],
                token=bidder_token,
                ai_base_url=slow_base_url,
                gateway_url=config.gateway_url,
                source_auction_id=source_id,
                timeout_ms=800,
            )
            assert similar["fallback_used"] is True
            assert similar["fallback_reason"] == "ai_timeout_800ms"
            assert similar["source"] == "fallback"
            assert source_id not in [item["auctionId"] for item in similar["items"]]
            assert len(similar["items"]) > 0

        asyncio.run(_verify())
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _run_outage_stopped_phase(
    config: IntegrationStackConfig,
    client: httpx.Client,
) -> dict[str, Any]:
    tokens = _login_tokens(client, config)
    admin_token = tokens["admin"]["accessToken"]
    seller_token = tokens["seller"]["accessToken"]
    bidder_token = tokens["bidder"]["accessToken"]
    bidder2_token = tokens["bidder2"]["accessToken"]

    # Confirm AI routes fail through gateway while ai-service is stopped
    ai_res = client.get(
        f"{config.gateway_url}/api/recommendations/for-me",
        headers={"Authorization": f"Bearer {bidder_token}"},
    )
    assert ai_res.status_code >= 500, f"Expected 5xx when AI stopped, got {ai_res.status_code}"

    # Create a clean ACTIVE auction and keep bidding + verify fallback works while AI is down
    cat_res = client.post(
        f"{config.gateway_url}/api/categories",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"name": f"TP02 Outage {uuid4().hex[:8]}", "description": "Outage resilience check"},
    )
    assert cat_res.status_code == 201, cat_res.text
    category_id = str(cat_res.json()["id"])

    product_ids = [
        _create_ready_product(
            client,
            config,
            seller_token,
            category_id,
            f"TP02 Outage Item {idx}-{uuid4().hex[:6]}",
        )
        for idx in range(2)
    ]
    now = datetime.now(UTC)
    source_auction_id = _create_auction(
        client,
        config,
        seller_token,
        product_id=product_ids[0],
        start_time=now + timedelta(seconds=4),
        end_time=now + timedelta(minutes=30),
    )
    peer_auction_id = _create_auction(
        client,
        config,
        seller_token,
        product_id=product_ids[1],
        start_time=now + timedelta(seconds=4),
        end_time=now + timedelta(minutes=30),
    )
    _wait_for_auction_status(
        client, config.gateway_url, source_auction_id, {"ACTIVE"}, timeout_seconds=35.0
    )
    _wait_for_auction_status(
        client, config.gateway_url, peer_auction_id, {"ACTIVE"}, timeout_seconds=35.0
    )

    # Bidding must succeed with HTTP 201 while ai-service is down
    for idx, (tok, amount) in enumerate(
        (
            (bidder_token, "100000"),
            (bidder2_token, "110000"),
            (bidder_token, "120000"),
        )
    ):
        bid_res = client.post(
            f"{config.gateway_url}/api/auctions/{source_auction_id}/bids",
            headers={
                "Authorization": f"Bearer {tok}",
                "Idempotency-Key": f"tp02-outage-bid-{uuid4()}-{idx}",
            },
            json={"amount": amount},
        )
        assert bid_res.status_code == 201, bid_res.text

    detail = client.get(f"{config.gateway_url}/api/auctions/{source_auction_id}").json()
    assert str(detail["currentPrice"]) == "120000"

    # Both recommendation APIs fall back cleanly to Auction/Product REST while AI is down
    async def _check_fallback() -> None:
        for_me = await fetch_recommendations_with_fallback(
            kind="for_me",
            user_id=SEED_ACCOUNTS["bidder"]["id"],
            token=bidder_token,
            ai_base_url=config.gateway_url,
            gateway_url=config.gateway_url,
            timeout_ms=800,
        )
        assert for_me["fallback_used"] is True
        assert for_me["source"] == "fallback"
        for_me_ids = [item["auctionId"] for item in for_me["items"]]
        assert peer_auction_id in for_me_ids
        assert source_auction_id not in for_me_ids

        similar = await fetch_recommendations_with_fallback(
            kind="similar",
            user_id=SEED_ACCOUNTS["bidder"]["id"],
            token=bidder_token,
            ai_base_url=config.gateway_url,
            gateway_url=config.gateway_url,
            source_auction_id=source_auction_id,
            timeout_ms=800,
        )
        assert similar["fallback_used"] is True
        assert similar["source"] == "fallback"
        similar_ids = [item["auctionId"] for item in similar["items"]]
        assert peer_auction_id in similar_ids
        assert source_auction_id not in similar_ids

    asyncio.run(_check_fallback())
    return {
        "auctionId": source_auction_id,
        "peerAuctionId": peer_auction_id,
        "expectedBidCount": 3,
    }


def _run_outage_recovered_phase(
    config: IntegrationStackConfig,
    client: httpx.Client,
    state: dict[str, Any],
) -> None:
    wait_for_ai_ready(config, timeout_seconds=60.0, settle_seconds=1.0)
    auction_id = str(state["auctionId"])
    expected_count = int(state["expectedBidCount"])

    engine = create_engine(
        sqlalchemy_database_url(config.ai_database_url),
        connect_args={"connect_timeout": 5},
    )
    try:
        deadline = time.monotonic() + 45.0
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
            if score_count >= expected_count:
                break
            time.sleep(0.5)
        else:
            raise AssertionError(
                f"Expected >= {expected_count} catch-up FraudScore rows for {auction_id}"
            )
    finally:
        engine.dispose()

    bidder_token = _login_tokens(client, config)["bidder"]["accessToken"]
    for_me_res = client.get(
        f"{config.gateway_url}/api/recommendations/for-me",
        headers={"Authorization": f"Bearer {bidder_token}"},
    )
    assert for_me_res.status_code == 200, for_me_res.text

    similar_res = client.get(
        f"{config.gateway_url}/api/auctions/{auction_id}/similar",
        headers={"Authorization": f"Bearer {bidder_token}"},
    )
    assert similar_res.status_code == 200, similar_res.text


def test_ai_outage_bidding_fallback_and_recovery(tmp_path: Path) -> None:
    config = load_integration_stack_config()
    phase = os.environ.get("AI_OUTAGE_PHASE", "").strip().lower()
    state_file = Path(
        os.environ.get("AI_OUTAGE_STATE_FILE", str(tmp_path / "tp02_outage_state.json"))
    )

    with httpx.Client(timeout=15.0) as client:
        if phase == "stopped":
            state = _run_outage_stopped_phase(config, client)
            state_file.parent.mkdir(parents=True, exist_ok=True)
            state_file.write_text(json.dumps(state), encoding="utf-8")
            return

        if phase == "recovered":
            state = json.loads(state_file.read_text(encoding="utf-8"))
            _run_outage_recovered_phase(config, client, state)
            return

        if shutil.which("docker") is None:
            pytest.skip(
                "docker binary unavailable in container; use AI_OUTAGE_PHASE=stopped|recovered"
            )

        try:
            subprocess.run(config.compose_cmd("stop", "ai-service"), check=True)
            state = _run_outage_stopped_phase(config, client)
        finally:
            subprocess.run(config.compose_cmd("start", "ai-service"), check=True)

        _run_outage_recovered_phase(config, client, state)
