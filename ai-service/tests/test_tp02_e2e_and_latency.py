"""Unit tests for T-P02 percentile math, provenance CSV, and 800ms timeout/fallback."""

from __future__ import annotations

import asyncio
import csv
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from tests.integration_fixtures import REPO_ROOT, load_benchmark_config
from tests.tp02_latency_runner import (
    AiClientHttpError,
    _confirm_user_has_not_bid,
    compute_percentile_ms,
    fetch_recommendations_with_fallback,
    summarize_scenario,
    validate_latency_csv,
    write_latency_csv,
)

USER_ID = "10000000-0000-4000-8000-000000000003"
SELLER_ID = "10000000-0000-4000-8000-000000000002"
CATEGORY_ID = "20000000-0000-4000-8000-000000000001"
OTHER_CAT_ID = "20000000-0000-4000-8000-000000000002"
SOURCE_ID = "30000000-0000-4000-8000-000000000001"
GOOD_AUC_ID = "30000000-0000-4000-8000-000000000002"
OWN_AUC_ID = "30000000-0000-4000-8000-000000000003"
BIDDED_AUC_ID = "30000000-0000-4000-8000-000000000004"
LATER_AUC_ID = "30000000-0000-4000-8000-000000000005"
PROD_ID = "40000000-0000-4000-8000-000000000001"
COMMIT_SHA = "b01e21036ddcc80eab5af53689918e82ba1837f1"


@pytest.mark.parametrize("case", ["empty", "truncated", "duplicate", "wrong_auction", "wrong_page"])
def test_fallback_bid_history_requires_complete_pages(case: str) -> None:
    bid = {"id": str(uuid4()), "auctionId": GOOD_AUC_ID, "bidderId": SELLER_ID}
    data = {"items": [], "total": 0, "page": 1, "pageSize": 100}
    if case == "truncated":
        data["total"] = 2
    elif case == "duplicate":
        data.update(items=[bid, bid], total=2)
    elif case == "wrong_auction":
        data.update(items=[{**bid, "auctionId": SOURCE_ID}], total=1)
    elif case == "wrong_page":
        data["page"] = 2

    async def verify() -> bool:
        transport = httpx.MockTransport(lambda _: httpx.Response(200, json=data))
        async with httpx.AsyncClient(transport=transport) as client:
            return await _confirm_user_has_not_bid(client, "http://gateway", GOOD_AUC_ID, USER_ID)

    assert asyncio.run(verify()) == (case == "empty")


def test_percentile_and_scenario_summary_rules() -> None:
    samples = [float(i) for i in range(1, 101)]
    assert compute_percentile_ms(samples, 50.0) == 50.0
    assert compute_percentile_ms(samples, 95.0) == 95.0
    assert compute_percentile_ms(samples, 99.0) == 99.0

    rec_pass = summarize_scenario(
        run_id=str(uuid4()),
        git_commit=COMMIT_SHA,
        seed=42,
        stack_project="auction-ai-verify",
        scenario="recommendations_for_me",
        route="/api/recommendations/for-me?limit=10",
        ai_state="ai_enabled",
        warmup_requests=30,
        measured_requests=300,
        concurrency=5,
        latencies_ms=[25.0] * 285 + [480.0] * 15,
        error_count=0,
        target_p95_ms=500.0,
    )
    assert rec_pass["passed"] is True
    assert rec_pass["p95_ms"] == 25.0
    assert rec_pass["error_rate"] == 0.0

    rec_fail_latency = summarize_scenario(
        run_id=str(uuid4()),
        git_commit=COMMIT_SHA,
        seed=42,
        stack_project="auction-ai-verify",
        scenario="recommendations_for_me",
        route="/api/recommendations/for-me?limit=10",
        ai_state="ai_enabled",
        warmup_requests=30,
        measured_requests=300,
        concurrency=5,
        latencies_ms=[50.0] * 284 + [520.0] * 16,
        error_count=0,
        target_p95_ms=500.0,
    )
    assert rec_fail_latency["p95_ms"] == 520.0
    assert rec_fail_latency["passed"] is False

    rec_fail_error = summarize_scenario(
        run_id=str(uuid4()),
        git_commit=COMMIT_SHA,
        seed=42,
        stack_project="auction-ai-verify",
        scenario="recommendations_for_me",
        route="/api/recommendations/for-me?limit=10",
        ai_state="ai_enabled",
        warmup_requests=30,
        measured_requests=300,
        concurrency=5,
        latencies_ms=[20.0] * 299,
        error_count=1,
        target_p95_ms=500.0,
    )
    assert rec_fail_error["passed"] is False
    assert rec_fail_error["error_rate"] > 0.0


def test_latency_csv_write_and_validation_rejects_drift(tmp_path: Path) -> None:
    run_id = str(uuid4())
    config = load_benchmark_config()
    rows = [
        summarize_scenario(
            run_id=run_id,
            git_commit=COMMIT_SHA,
            seed=42,
            stack_project="auction-ai-verify",
            scenario="recommendations_for_me",
            route="/api/recommendations/for-me?limit=10",
            ai_state="ai_enabled",
            warmup_requests=30,
            measured_requests=300,
            concurrency=5,
            latencies_ms=[40.0] * 300,
            error_count=0,
            target_p95_ms=500.0,
        ),
        summarize_scenario(
            run_id=run_id,
            git_commit=COMMIT_SHA,
            seed=42,
            stack_project="auction-ai-verify",
            scenario="recommendations_similar",
            route="/api/auctions/{sourceAuctionId}/similar?limit=10",
            ai_state="ai_enabled",
            warmup_requests=30,
            measured_requests=300,
            concurrency=5,
            latencies_ms=[45.0] * 300,
            error_count=0,
            target_p95_ms=500.0,
        ),
        summarize_scenario(
            run_id=run_id,
            git_commit=COMMIT_SHA,
            seed=42,
            stack_project="auction-ai-verify",
            scenario="bid_baseline_ai_disabled",
            route="/api/auctions/{auctionId}/bids",
            ai_state="ai_disabled",
            warmup_requests=30,
            measured_requests=300,
            concurrency=5,
            latencies_ms=[30.0] * 300,
            error_count=0,
            target_p95_ms=None,
        ),
        summarize_scenario(
            run_id=run_id,
            git_commit=COMMIT_SHA,
            seed=42,
            stack_project="auction-ai-verify",
            scenario="bid_with_ai_enabled",
            route="/api/auctions/{auctionId}/bids",
            ai_state="ai_enabled",
            warmup_requests=30,
            measured_requests=300,
            concurrency=5,
            latencies_ms=[32.0] * 300,
            error_count=0,
            target_p95_ms=33.0,
        ),
    ]

    csv_path = write_latency_csv(rows, tmp_path / "latency.csv", config)
    parsed = validate_latency_csv(csv_path, config, require_all_passed=True)
    assert len(parsed) == 4
    assert list(parsed[0].keys()) == list(config["provenance"]["requiredColumns"])

    # Drift check: > 10% bid p95 increase fails validation
    rows[-1] = summarize_scenario(
        run_id=run_id,
        git_commit=COMMIT_SHA,
        seed=42,
        stack_project="auction-ai-verify",
        scenario="bid_with_ai_enabled",
        route="/api/auctions/{auctionId}/bids",
        ai_state="ai_enabled",
        warmup_requests=30,
        measured_requests=300,
        concurrency=5,
        latencies_ms=[35.0] * 300,
        error_count=0,
        target_p95_ms=33.0,
    )
    bad_csv = write_latency_csv(rows, tmp_path / "bad_latency.csv", config)
    with pytest.raises(ValueError, match="did not pass"):
        validate_latency_csv(bad_csv, config, require_all_passed=True)

    # Bad header check
    missing_col_csv = tmp_path / "missing_col.csv"
    with csv_path.open("r", encoding="utf-8") as src:
        orig_rows = list(csv.reader(src))
    with missing_col_csv.open("w", encoding="utf-8", newline="") as dst:
        writer = csv.writer(dst)
        for raw_row in orig_rows:
            writer.writerow(raw_row[:-1])
    with pytest.raises(ValueError, match="columns mismatch"):
        validate_latency_csv(missing_col_csv, config)


def _mock_gateway_handler(
    *,
    ai_mode: str,
    gateway_down: bool = False,
) -> httpx.MockTransport:
    now = datetime.now(UTC)
    auctions = {
        SOURCE_ID: {
            "id": SOURCE_ID,
            "productId": PROD_ID,
            "sellerId": SELLER_ID,
            "categoryId": CATEGORY_ID,
            "status": "ACTIVE",
            "startTime": (now - timedelta(hours=1)).isoformat(),
            "endTime": (now + timedelta(hours=1)).isoformat(),
        },
        GOOD_AUC_ID: {
            "id": GOOD_AUC_ID,
            "productId": PROD_ID,
            "sellerId": SELLER_ID,
            "categoryId": CATEGORY_ID,
            "status": "ACTIVE",
            "startTime": (now - timedelta(hours=1)).isoformat(),
            "endTime": (now + timedelta(hours=2)).isoformat(),
        },
        OWN_AUC_ID: {
            "id": OWN_AUC_ID,
            "productId": PROD_ID,
            "sellerId": USER_ID,
            "categoryId": CATEGORY_ID,
            "status": "ACTIVE",
            "startTime": (now - timedelta(hours=1)).isoformat(),
            "endTime": (now + timedelta(hours=1)).isoformat(),
        },
        BIDDED_AUC_ID: {
            "id": BIDDED_AUC_ID,
            "productId": PROD_ID,
            "sellerId": SELLER_ID,
            "categoryId": CATEGORY_ID,
            "status": "ACTIVE",
            "startTime": (now - timedelta(hours=1)).isoformat(),
            "endTime": (now + timedelta(hours=1)).isoformat(),
        },
        LATER_AUC_ID: {
            "id": LATER_AUC_ID,
            "productId": PROD_ID,
            "sellerId": SELLER_ID,
            "categoryId": OTHER_CAT_ID,
            "status": "PENDING",
            "startTime": (now + timedelta(hours=2)).isoformat(),
            "endTime": (now + timedelta(hours=5)).isoformat(),
        },
    }

    async def handle(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        path = request.url.path
        if host == "ai.local":
            if ai_mode == "timeout":
                await asyncio.sleep(0.35)
                return httpx.Response(200, json={"items": [], "source": "hybrid"})
            if ai_mode == "503":
                return httpx.Response(503, json={"code": "UNAVAILABLE", "message": "AI down"})
            if ai_mode == "403":
                return httpx.Response(403, json={"code": "FORBIDDEN", "message": "Forbidden"})
            if ai_mode == "404":
                return httpx.Response(404, json={"code": "NOT_FOUND", "message": "Not found"})
            return httpx.Response(
                200, json={"items": [{"auctionId": GOOD_AUC_ID, "score": 0.9}], "source": "hybrid"}
            )

        if gateway_down:
            return httpx.Response(503, json={"code": "GATEWAY_DOWN"})

        if path == "/api/auctions":
            status = request.url.params.get("status")
            cat = request.url.params.get("categoryId")
            rows = [
                row
                for row in auctions.values()
                if row["status"] == status and (cat is None or row["categoryId"] == cat)
            ]
            return httpx.Response(
                200, json={"items": rows, "total": len(rows), "page": 1, "pageSize": 100}
            )
        if path.startswith("/api/auctions/") and path.endswith("/bids"):
            aid = path.split("/")[3]
            items = (
                [{"id": str(uuid4()), "auctionId": aid, "bidderId": USER_ID}]
                if aid == BIDDED_AUC_ID
                else []
            )
            return httpx.Response(
                200, json={"items": items, "total": len(items), "page": 1, "pageSize": 100}
            )
        if path.startswith("/api/auctions/"):
            aid = path.split("/")[3]
            if aid not in auctions:
                return httpx.Response(404, json={"code": "NOT_FOUND"})
            return httpx.Response(200, json=auctions[aid])
        if path.startswith("/api/products/"):
            return httpx.Response(200, json={"id": PROD_ID, "categoryId": CATEGORY_ID})
        return httpx.Response(404)

    return httpx.MockTransport(handle)


def test_timeout_and_5xx_fallback_and_auth_propagation() -> None:
    async def _run() -> None:
        # 1. Timeout exceeds short 80ms budget -> fallback excludes own/bidded/source auctions
        async with httpx.AsyncClient(transport=_mock_gateway_handler(ai_mode="timeout")) as client:
            res = await fetch_recommendations_with_fallback(
                kind="similar",
                user_id=USER_ID,
                token="tok",
                ai_base_url="http://ai.local",
                gateway_url="http://gw.local",
                source_auction_id=SOURCE_ID,
                timeout_ms=80,
                client=client,
            )
            assert res["fallback_used"] is True
            assert res["fallback_reason"] == "ai_timeout_80ms"
            assert res["source"] == "fallback"
            assert [item["auctionId"] for item in res["items"]] == [GOOD_AUC_ID, LATER_AUC_ID]

        # 2. 503 outage falls back cleanly for for_me
        async with httpx.AsyncClient(transport=_mock_gateway_handler(ai_mode="503")) as client:
            res = await fetch_recommendations_with_fallback(
                kind="for_me",
                user_id=USER_ID,
                token="tok",
                ai_base_url="http://ai.local",
                gateway_url="http://gw.local",
                timeout_ms=800,
                client=client,
            )
            assert res["fallback_used"] is True
            assert res["fallback_reason"] == "ai_http_503"
            ids = {item["auctionId"] for item in res["items"]}
            assert ids == {SOURCE_ID, GOOD_AUC_ID, LATER_AUC_ID}
            assert OWN_AUC_ID not in ids
            assert BIDDED_AUC_ID not in ids

        # 3. 403 / 404 propagate without masking as fallback
        for status_code in (403, 404):
            async with httpx.AsyncClient(
                transport=_mock_gateway_handler(ai_mode=str(status_code))
            ) as client:
                with pytest.raises(AiClientHttpError) as exc_info:
                    await fetch_recommendations_with_fallback(
                        kind="for_me",
                        user_id=USER_ID,
                        token="tok",
                        ai_base_url="http://ai.local",
                        gateway_url="http://gw.local",
                        client=client,
                    )
                assert exc_info.value.status == status_code

        # 4. Upstream Auction REST outage -> fail closed empty items
        async with httpx.AsyncClient(
            transport=_mock_gateway_handler(ai_mode="503", gateway_down=True)
        ) as client:
            res = await fetch_recommendations_with_fallback(
                kind="for_me",
                user_id=USER_ID,
                token="tok",
                ai_base_url="http://ai.local",
                gateway_url="http://gw.local",
                client=client,
            )
            assert res["fallback_used"] is True
            assert res["fallback_reason"] == "upstream_unavailable"
            assert res["items"] == []

    asyncio.run(_run())


def test_committed_latency_csv_matches_d01_provenance() -> None:
    csv_path = REPO_ROOT / "results" / "latency.csv"
    if not csv_path.is_file():
        pytest.skip("results/latency.csv is generated after benchmark execution")
    rows = validate_latency_csv(csv_path, load_benchmark_config(), require_all_passed=False)
    assert len(rows) == 4
    expected_seed = json.loads(
        (REPO_ROOT / "ai-service/tests/fixtures/load_config.json").read_text()
    )["seed"]
    for row in rows:
        assert int(row["seed"]) == expected_seed
        assert int(row["success_count"]) == 300
        assert int(row["error_count"]) == 0
        assert float(row["error_rate"]) == 0.0
