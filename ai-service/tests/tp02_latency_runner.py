"""Real gateway load runner, timeout/fallback parity helper, and provenance CSV for T-P02."""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import math
import re
import subprocess
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

import httpx

from tests.integration_fixtures import (
    REPO_ROOT,
    SEED_ACCOUNTS,
    IntegrationStackConfig,
    _iso_utc,
    _login_user,
    _wait_for_auction_status,
    generate_valid_bid_schedule,
    load_benchmark_config,
    load_integration_stack_config,
    seed_isolated_stack_fixtures,
)

REQUIRED_SCENARIOS = (
    "recommendations_for_me",
    "recommendations_similar",
    "bid_baseline_ai_disabled",
    "bid_with_ai_enabled",
)
_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


class AiClientHttpError(RuntimeError):
    """Non-fallback HTTP error (e.g. 400/401/403/404) propagated to caller."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def compute_percentile_ms(samples_ms: Sequence[float], percentile: float) -> float:
    """Compute nearest-rank percentile latency in milliseconds rounded to 3 decimals."""
    if not samples_ms:
        raise ValueError("samples_ms must not be empty")
    if not (0.0 < percentile <= 100.0):
        raise ValueError("percentile must be in (0, 100]")
    ordered = sorted(float(x) for x in samples_ms)
    rank = max(0, min(len(ordered) - 1, math.ceil(percentile / 100.0 * len(ordered)) - 1))
    return round(ordered[rank], 3)


def summarize_scenario(
    *,
    run_id: str,
    git_commit: str,
    seed: int,
    stack_project: str,
    scenario: str,
    route: str,
    ai_state: str,
    warmup_requests: int,
    measured_requests: int,
    concurrency: int,
    latencies_ms: Sequence[float],
    error_count: int,
    target_p95_ms: float | None,
    max_error_rate: float = 0.0,
    recorded_at_utc: str | None = None,
) -> dict[str, Any]:
    """Summarize one benchmark scenario into a provenance row matching load_config.json."""
    if measured_requests <= 0:
        raise ValueError("measured_requests must be positive")
    if error_count < 0:
        raise ValueError("error_count must be >= 0")
    success_count = len(latencies_ms)
    if success_count + error_count != measured_requests:
        raise ValueError(
            f"success_count ({success_count}) + error_count ({error_count}) "
            f"must equal measured_requests ({measured_requests})"
        )

    error_rate = round(error_count / measured_requests, 6)
    if latencies_ms:
        p50_ms = compute_percentile_ms(latencies_ms, 50.0)
        p95_ms = compute_percentile_ms(latencies_ms, 95.0)
        p99_ms = compute_percentile_ms(latencies_ms, 99.0)
    else:
        p50_ms = 0.0
        p95_ms = 0.0
        p99_ms = 0.0

    passed = (
        success_count > 0
        and error_rate <= max_error_rate
        and (target_p95_ms is None or p95_ms <= target_p95_ms)
    )
    timestamp = recorded_at_utc or _iso_utc(datetime.now(UTC))
    return {
        "run_id": run_id,
        "git_commit": git_commit,
        "seed": seed,
        "stack_project": stack_project,
        "scenario": scenario,
        "route": route,
        "ai_state": ai_state,
        "warmup_requests": warmup_requests,
        "measured_requests": measured_requests,
        "concurrency": concurrency,
        "success_count": success_count,
        "error_count": error_count,
        "error_rate": error_rate,
        "p50_ms": p50_ms,
        "p95_ms": p95_ms,
        "p99_ms": p99_ms,
        "target_p95_ms": round(target_p95_ms, 3) if target_p95_ms is not None else None,
        "passed": passed,
        "recorded_at_utc": timestamp,
    }


def _format_csv_row(row: Mapping[str, Any], columns: Sequence[str]) -> dict[str, str]:
    formatted: dict[str, str] = {}
    for col in columns:
        value = row.get(col)
        if col == "passed":
            if isinstance(value, bool):
                formatted[col] = "true" if value else "false"
            elif str(value).lower() in {"true", "false"}:
                formatted[col] = str(value).lower()
            else:
                raise ValueError(f"Invalid passed value: {value!r}")
        elif col == "target_p95_ms":
            formatted[col] = "" if value in {None, ""} else f"{float(value):.3f}"
        elif col in {"p50_ms", "p95_ms", "p99_ms"}:
            formatted[col] = f"{float(value):.3f}"
        elif col == "error_rate":
            formatted[col] = f"{float(value):.6f}"
        else:
            formatted[col] = "" if value is None else str(value)
    return formatted


def write_latency_csv(
    rows: Sequence[Mapping[str, Any]],
    output_path: Path,
    config: Mapping[str, Any] | None = None,
) -> Path:
    """Write benchmark rows to CSV using exact D01 provenance column order."""
    benchmark_config = dict(config) if config is not None else load_benchmark_config()
    columns: list[str] = list(benchmark_config["provenance"]["requiredColumns"])
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow(_format_csv_row(row, columns))
    return output_path


def validate_latency_csv(
    csv_path: Path,
    config: Mapping[str, Any] | None = None,
    *,
    require_all_passed: bool = True,
) -> list[dict[str, str]]:
    """Validate schema, workload parameters, provenance, and pass criteria of latency.csv."""
    if not csv_path.is_file():
        raise ValueError(f"Latency CSV does not exist: {csv_path}")

    benchmark_config = dict(config) if config is not None else load_benchmark_config()
    expected_columns: list[str] = list(benchmark_config["provenance"]["requiredColumns"])
    workload = benchmark_config["workload"]
    rec_target = float(benchmark_config["targets"]["recommendations"]["p95MaxMs"])
    max_bid_inc_pct = float(benchmark_config["targets"]["bidComparison"]["maxP95IncreasePct"])

    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != expected_columns:
            raise ValueError(
                f"CSV columns mismatch: expected {expected_columns}, got {reader.fieldnames}"
            )
        rows = list(reader)

    if not rows:
        raise ValueError("Latency CSV has no rows")

    by_scenario: dict[str, dict[str, str]] = {}
    for row in rows:
        scenario = row["scenario"]
        if scenario in by_scenario:
            raise ValueError(f"Duplicate scenario row: {scenario}")
        by_scenario[scenario] = row

        UUID(row["run_id"])
        if not _HEX40_RE.match(row["git_commit"]):
            raise ValueError(f"Invalid 40-char git_commit: {row['git_commit']!r}")
        if int(row["seed"]) != int(benchmark_config["seed"]):
            raise ValueError(f"Unexpected seed in CSV: {row['seed']!r}")
        if int(row["warmup_requests"]) != int(workload["warmupRequests"]):
            raise ValueError(f"Unexpected warmup_requests: {row['warmup_requests']!r}")
        if int(row["measured_requests"]) != int(workload["measuredRequestsPerRoute"]):
            raise ValueError(f"Unexpected measured_requests: {row['measured_requests']!r}")
        if int(row["concurrency"]) != int(workload["concurrency"]):
            raise ValueError(f"Unexpected concurrency: {row['concurrency']!r}")

        success_count = int(row["success_count"])
        error_count = int(row["error_count"])
        measured_requests = int(row["measured_requests"])
        if success_count + error_count != measured_requests:
            raise ValueError(f"Counts mismatch in scenario {scenario}")

        error_rate = float(row["error_rate"])
        if not (0.0 <= error_rate <= 1.0):
            raise ValueError(f"Out of range error_rate in {scenario}: {error_rate}")

        p50 = float(row["p50_ms"])
        p95 = float(row["p95_ms"])
        p99 = float(row["p99_ms"])
        if not (0.0 <= p50 <= p95 <= p99):
            raise ValueError(f"Invalid latency ordering in {scenario}: {p50}, {p95}, {p99}")

        recorded_at = datetime.fromisoformat(row["recorded_at_utc"].replace("Z", "+00:00"))
        if recorded_at.tzinfo is None:
            raise ValueError(f"recorded_at_utc must be timezone-aware in {scenario}")

        if row["passed"] not in {"true", "false"}:
            raise ValueError(f"Invalid passed flag in {scenario}: {row['passed']!r}")
        raw_target = row["target_p95_ms"].strip()
        expected_passed = (
            success_count > 0 and error_rate == 0.0 and (not raw_target or p95 <= float(raw_target))
        )
        if (row["passed"] == "true") != expected_passed:
            raise ValueError(f"Inconsistent passed flag in {scenario}")
        if require_all_passed:
            if row["passed"] != "true":
                raise ValueError(f"Scenario {scenario} did not pass")
            if error_rate != 0.0:
                raise ValueError(f"Scenario {scenario} has non-zero error_rate={error_rate}")

    missing = [name for name in REQUIRED_SCENARIOS if name not in by_scenario]
    if missing:
        raise ValueError(f"Missing required benchmark scenarios: {missing}")

    if require_all_passed:
        for rec_name in ("recommendations_for_me", "recommendations_similar"):
            rec_p95 = float(by_scenario[rec_name]["p95_ms"])
            if rec_p95 > rec_target:
                raise ValueError(f"{rec_name} p95_ms={rec_p95} exceeds target {rec_target}")

        baseline_p95 = float(by_scenario["bid_baseline_ai_disabled"]["p95_ms"])
        enabled_p95 = float(by_scenario["bid_with_ai_enabled"]["p95_ms"])
        allowed_max = baseline_p95 * (1.0 + max_bid_inc_pct / 100.0)
        if enabled_p95 > allowed_max + 1e-6:
            raise ValueError(
                f"bid_with_ai_enabled p95_ms={enabled_p95} exceeds +{max_bid_inc_pct}% "
                f"of baseline {baseline_p95} ({allowed_max:.3f})"
            )

    return rows


def resolve_git_commit(repo_root: Path = REPO_ROOT) -> str:
    """Resolve current 40-char git HEAD commit SHA."""
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=True,
    )
    sha = result.stdout.strip()
    if not _HEX40_RE.match(sha):
        raise RuntimeError(f"Unexpected git commit SHA: {sha!r}")
    return sha


def _create_short_uuid(
    client: httpx.Client, url: str, headers: dict[str, str], body: dict[str, Any]
) -> str:
    res = client.post(url, headers=headers, json=body)
    if res.status_code not in {201, 202}:
        raise RuntimeError(f"POST {url} failed: HTTP {res.status_code} {res.text}")
    return str(res.json()["id"])


def create_bid_benchmark_pool(
    stack_config: IntegrationStackConfig,
    *,
    seed: int = 42,
    tag: str,
) -> list[str]:
    """Create a fresh 5-auction ACTIVE pool via public REST for isolated bid benchmarking."""
    if not stack_config.seed_password:
        raise ValueError("SEED_PASSWORD is required to create bid benchmark pool")

    benchmark_config = load_benchmark_config()
    bid_cfg = benchmark_config["targets"]["bidComparison"]
    pool_size = int(bid_cfg["auctionsPerBenchmarkPool"])
    starting_price = str(bid_cfg["startingPriceVnd"])
    bid_increment = str(bid_cfg["bidIncrementVnd"])
    run_suffix = f"{tag}-{uuid4().hex[:8]}"

    with httpx.Client(timeout=15.0) as client:
        admin_token = _login_user(
            client,
            stack_config.gateway_url,
            SEED_ACCOUNTS["admin"]["email"],
            stack_config.seed_password,
        )["accessToken"]
        seller_token = _login_user(
            client,
            stack_config.gateway_url,
            SEED_ACCOUNTS["seller"]["email"],
            stack_config.seed_password,
        )["accessToken"]

        cat_res = client.post(
            f"{stack_config.gateway_url}/api/categories",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={
                "name": f"TP02 Bench {seed} {run_suffix}",
                "description": "T-P02 isolated bid benchmark pool category",
            },
        )
        if cat_res.status_code != 201:
            raise RuntimeError(f"Create category failed: HTTP {cat_res.status_code} {cat_res.text}")
        category_id = str(cat_res.json()["id"])

        product_ids: list[str] = []
        for idx in range(pool_size):
            product_id = _create_short_uuid(
                client,
                f"{stack_config.gateway_url}/api/products",
                {"Authorization": f"Bearer {seller_token}"},
                {
                    "categoryId": category_id,
                    "title": f"TP02 Bench Item {run_suffix}-{idx}",
                    "description": "Clean auction item for T-P02 p95 bid latency measurement.",
                    "condition": "NEW",
                    "images": [
                        {
                            "url": f"https://cdn.example.test/tp02/{run_suffix}-{idx}.jpg",
                            "isPrimary": True,
                        }
                    ],
                },
            )
            patch_res = client.patch(
                f"{stack_config.gateway_url}/api/products/{product_id}",
                headers={"Authorization": f"Bearer {seller_token}"},
                json={"status": "READY"},
            )
            if patch_res.status_code != 200:
                raise RuntimeError(
                    f"Ready product failed: HTTP {patch_res.status_code} {patch_res.text}"
                )
            product_ids.append(product_id)

        auction_ids: list[str] = []
        now = datetime.now(UTC)
        start_time = _iso_utc(now + timedelta(seconds=5))
        end_time = _iso_utc(now + timedelta(hours=2))
        for idx, product_id in enumerate(product_ids):
            auction_id = _create_short_uuid(
                client,
                f"{stack_config.gateway_url}/api/auctions",
                {
                    "Authorization": f"Bearer {seller_token}",
                    "Idempotency-Key": f"tp02-{run_suffix}-auc-{idx}",
                },
                {
                    "productId": product_id,
                    "startingPrice": starting_price,
                    "bidIncrement": bid_increment,
                    "startTime": start_time,
                    "endTime": end_time,
                },
            )
            auction_ids.append(auction_id)

        for auction_id in auction_ids:
            _wait_for_auction_status(
                client,
                stack_config.gateway_url,
                auction_id,
                {"ACTIVE"},
                timeout_seconds=45.0,
            )

    return auction_ids


async def _measure_get_route(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
    *,
    warmup_requests: int,
    measured_requests: int,
    concurrency: int,
) -> tuple[list[float], int]:
    semaphore = asyncio.Semaphore(concurrency)

    async def _one(record: bool) -> float | None:
        async with semaphore:
            started = time.perf_counter()
            try:
                response = await client.get(url, headers=headers)
                elapsed_ms = (time.perf_counter() - started) * 1000.0
            except httpx.HTTPError:
                return None if not record else -1.0
            if response.status_code != 200:
                return None if not record else -1.0
            return elapsed_ms if record else 0.0

    await asyncio.gather(*(_one(False) for _ in range(warmup_requests)))
    results = await asyncio.gather(*(_one(True) for _ in range(measured_requests)))
    latencies: list[float] = []
    error_count = 0
    for item in results:
        if item is None or item < 0:
            error_count += 1
        else:
            latencies.append(item)
    return latencies, error_count


async def benchmark_recommendations(
    stack_config: IntegrationStackConfig,
    *,
    seed: int = 42,
    run_id: str,
    git_commit: str,
    source_auction_id: str | None = None,
    benchmark_config: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Run D01 load benchmark for both recommendation APIs through KrakenD."""
    cfg = dict(benchmark_config) if benchmark_config is not None else load_benchmark_config()
    workload = cfg["workload"]
    rec_cfg = cfg["targets"]["recommendations"]
    warmup = int(workload["warmupRequests"])
    measured = int(workload["measuredRequestsPerRoute"])
    concurrency = int(workload["concurrency"])
    timeout_seconds = float(workload["gatewayTimeoutMs"]) / 1000.0
    target_p95 = float(rec_cfg["p95MaxMs"])
    max_error_rate = float(rec_cfg["maxErrorRate"])

    resolved_source_id = source_auction_id
    if resolved_source_id is None:
        manifest = seed_isolated_stack_fixtures(stack_config, seed=seed)
        resolved_source_id = str(manifest["benchmarkPoolAuctionIds"][0])

    with httpx.Client(timeout=10.0) as sync_client:
        bidder_token = _login_user(
            sync_client,
            stack_config.gateway_url,
            SEED_ACCOUNTS["bidder"]["email"],
            stack_config.seed_password,
        )["accessToken"]

    headers = {"Authorization": f"Bearer {bidder_token}"}
    rows: list[dict[str, Any]] = []
    async with httpx.AsyncClient(timeout=timeout_seconds) as async_client:
        specs = (
            (
                "recommendations_for_me",
                "/api/recommendations/for-me?limit=10",
                f"{stack_config.gateway_url}/api/recommendations/for-me?limit=10",
            ),
            (
                "recommendations_similar",
                "/api/auctions/{sourceAuctionId}/similar?limit=10",
                f"{stack_config.gateway_url}/api/auctions/{resolved_source_id}/similar?limit=10",
            ),
        )
        for scenario, route_template, full_url in specs:
            latencies_ms, error_count = await _measure_get_route(
                async_client,
                full_url,
                headers,
                warmup_requests=warmup,
                measured_requests=measured,
                concurrency=concurrency,
            )
            rows.append(
                summarize_scenario(
                    run_id=run_id,
                    git_commit=git_commit,
                    seed=seed,
                    stack_project=stack_config.project,
                    scenario=scenario,
                    route=route_template,
                    ai_state="ai_enabled",
                    warmup_requests=warmup,
                    measured_requests=measured,
                    concurrency=concurrency,
                    latencies_ms=latencies_ms,
                    error_count=error_count,
                    target_p95_ms=target_p95,
                    max_error_rate=max_error_rate,
                )
            )
    return rows


async def benchmark_bids(
    stack_config: IntegrationStackConfig,
    *,
    ai_state: Literal["ai_disabled", "ai_enabled"],
    seed: int = 42,
    run_id: str,
    git_commit: str,
    baseline_p95_ms: float | None = None,
    benchmark_config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run D01 valid bid workload through KrakenD for ai_disabled or ai_enabled."""
    cfg = dict(benchmark_config) if benchmark_config is not None else load_benchmark_config()
    workload = cfg["workload"]
    bid_cfg = cfg["targets"]["bidComparison"]
    warmup = int(workload["warmupRequests"])
    measured = int(workload["measuredRequestsPerRoute"])
    concurrency = int(workload["concurrency"])
    timeout_seconds = float(workload["gatewayTimeoutMs"]) / 1000.0
    max_inc_pct = float(bid_cfg["maxP95IncreasePct"])

    if warmup % concurrency != 0 or measured % concurrency != 0:
        raise ValueError(
            "warmupRequests and measuredRequestsPerRoute must divide evenly by concurrency"
        )

    pool_ids = create_bid_benchmark_pool(stack_config, seed=seed, tag=ai_state)
    total_requests = warmup + measured
    state_prefix = "d" if ai_state == "ai_disabled" else "e"
    schedule = generate_valid_bid_schedule(
        pool_ids,
        total_requests=total_requests,
        starting_price=int(bid_cfg["startingPriceVnd"]),
        bid_increment=int(bid_cfg["bidIncrementVnd"]),
        seed=seed,
        run_id=f"{state_prefix}{uuid4().hex[:7]}",
    )

    per_worker: dict[int, list[dict[str, Any]]] = {idx: [] for idx in range(concurrency)}
    for entry in schedule:
        per_worker[int(entry["workerIndex"])].append(entry)

    warmup_per_worker = warmup // concurrency

    with httpx.Client(timeout=10.0) as sync_client:
        tokens = {
            key: _login_user(
                sync_client,
                stack_config.gateway_url,
                SEED_ACCOUNTS[key]["email"],
                stack_config.seed_password,
            )["accessToken"]
            for key in ("bidder", "bidder2")
        }

    async def _run_worker(
        client: httpx.AsyncClient,
        entries: list[dict[str, Any]],
    ) -> tuple[list[float], int]:
        worker_latencies: list[float] = []
        worker_errors = 0
        for step_idx, entry in enumerate(entries):
            is_measured = step_idx >= warmup_per_worker
            url = f"{stack_config.gateway_url}/api/auctions/{entry['auctionId']}/bids"
            headers = {
                "Authorization": f"Bearer {tokens[entry['bidderAccountKey']]}",
                "Idempotency-Key": entry["idempotencyKey"],
            }
            started = time.perf_counter()
            try:
                res = await client.post(url, headers=headers, json={"amount": entry["amount"]})
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                ok = res.status_code == 201
            except httpx.HTTPError:
                elapsed_ms = 0.0
                ok = False
            if is_measured:
                if ok:
                    worker_latencies.append(elapsed_ms)
                else:
                    worker_errors += 1
        return worker_latencies, worker_errors

    async with httpx.AsyncClient(timeout=timeout_seconds) as async_client:
        worker_results = await asyncio.gather(
            *(_run_worker(async_client, per_worker[idx]) for idx in range(concurrency))
        )

    latencies_ms: list[float] = []
    error_count = 0
    for w_lat, w_err in worker_results:
        latencies_ms.extend(w_lat)
        error_count += w_err

    scenario = "bid_baseline_ai_disabled" if ai_state == "ai_disabled" else "bid_with_ai_enabled"
    target_p95: float | None = None
    if ai_state == "ai_enabled" and baseline_p95_ms is not None:
        target_p95 = round(baseline_p95_ms * (1.0 + max_inc_pct / 100.0), 3)

    return summarize_scenario(
        run_id=run_id,
        git_commit=git_commit,
        seed=seed,
        stack_project=stack_config.project,
        scenario=scenario,
        route=str(bid_cfg["route"]["path"]),
        ai_state=ai_state,
        warmup_requests=warmup,
        measured_requests=measured,
        concurrency=concurrency,
        latencies_ms=latencies_ms,
        error_count=error_count,
        target_p95_ms=target_p95,
        max_error_rate=0.0,
    )


def wait_for_ai_ready(
    stack_config: IntegrationStackConfig,
    *,
    timeout_seconds: float = 60.0,
    settle_seconds: float = 5.0,
) -> dict[str, Any]:
    """Poll AI /readyz until HTTP 200, then wait for background catch-up to settle."""
    deadline = time.monotonic() + timeout_seconds
    last_error: str = "no response"
    with httpx.Client(timeout=3.0) as client:
        while time.monotonic() < deadline:
            try:
                res = client.get(f"{stack_config.ai_direct_url}/readyz")
                if res.status_code == 200:
                    if settle_seconds > 0:
                        time.sleep(settle_seconds)
                    return dict(res.json())
                last_error = f"HTTP {res.status_code}"
            except httpx.HTTPError as error:
                last_error = str(error)
            time.sleep(0.5)
    raise TimeoutError(f"AI /readyz did not become ready within {timeout_seconds}s: {last_error}")


def _is_valid_uuid(value: object) -> bool:
    return isinstance(value, str) and bool(_UUID_RE.match(value.strip()))


def _parse_iso_ms(value: object) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.timestamp() * 1000.0


def _is_candidate_eligible(
    auction: Mapping[str, Any],
    *,
    current_user_id: str,
    now_ms: float,
    source_auction_id: str | None = None,
) -> bool:
    auction_id = auction.get("id")
    product_id = auction.get("productId")
    seller_id = auction.get("sellerId")
    if not (
        _is_valid_uuid(auction_id) and _is_valid_uuid(product_id) and _is_valid_uuid(seller_id)
    ):
        return False
    assert isinstance(auction_id, str)
    assert isinstance(seller_id, str)
    if seller_id.lower() == current_user_id.lower():
        return False
    if source_auction_id and auction_id.lower() == source_auction_id.lower():
        return False

    start_ms = _parse_iso_ms(auction.get("startTime"))
    end_ms = _parse_iso_ms(auction.get("endTime"))
    if start_ms is None or end_ms is None or end_ms <= start_ms:
        return False

    status = auction.get("status")
    if status == "ACTIVE":
        return end_ms > now_ms
    if status == "PENDING":
        return now_ms < start_ms <= now_ms + 24 * 60 * 60 * 1000.0
    return False


async def _fetch_all_auction_pages(
    client: httpx.AsyncClient,
    gateway_url: str,
    *,
    status: str,
    sort: str,
    category_id: str | None = None,
) -> list[dict[str, Any]]:
    page = 1
    expected_total: int | None = None
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    while True:
        params: dict[str, Any] = {"status": status, "sort": sort, "page": page, "pageSize": 100}
        if category_id:
            params["categoryId"] = category_id
        res = await client.get(f"{gateway_url}/api/auctions", params=params)
        if res.status_code != 200:
            raise RuntimeError(f"List auctions failed: HTTP {res.status_code}")
        body = res.json()
        rows = body.get("items")
        total = body.get("total")
        if not isinstance(rows, list) or not isinstance(total, int) or total < 0:
            raise RuntimeError("Invalid auction listing shape")
        if expected_total is not None and total != expected_total:
            raise RuntimeError("Pagination total changed mid-scan")
        expected_total = total
        for row in rows:
            row_id = str(row.get("id", "")).lower()
            if not _is_valid_uuid(row_id) or row.get("status") != status:
                raise RuntimeError("Invalid auction row")
            if row_id not in seen:
                seen.add(row_id)
                items.append(dict(row))
        if len(seen) >= total or not rows:
            return items
        page += 1


async def _confirm_user_has_not_bid(
    client: httpx.AsyncClient,
    gateway_url: str,
    auction_id: str,
    current_user_id: str,
) -> bool:
    page = 1
    seen: set[str] = set()
    try:
        while True:
            res = await client.get(
                f"{gateway_url}/api/auctions/{auction_id}/bids",
                params={"page": page, "pageSize": 100},
            )
            if res.status_code != 200:
                return False
            body = res.json()
            rows = body.get("items")
            total = body.get("total")
            if not isinstance(rows, list) or not isinstance(total, int) or total < 0:
                return False
            for bid in rows:
                bid_id = str(bid.get("id", "")).lower()
                bidder_id = str(bid.get("bidderId", "")).lower()
                if not _is_valid_uuid(bid_id) or not _is_valid_uuid(bidder_id):
                    return False
                if bidder_id == current_user_id.lower():
                    return False
                seen.add(bid_id)
            if len(seen) >= total or not rows:
                return True
            page += 1
    except httpx.HTTPError:
        return False


async def _resolve_product_category(
    client: httpx.AsyncClient,
    gateway_url: str,
    product_id: str,
    cache: dict[str, str | None],
) -> str | None:
    key = product_id.lower()
    if key in cache:
        return cache[key]
    try:
        res = await client.get(f"{gateway_url}/api/products/{product_id}")
        if res.status_code != 200:
            cache[key] = None
            return None
        product = res.json()
        cat_id = product.get("categoryId") or (product.get("category") or {}).get("id")
        resolved = str(cat_id).lower() if _is_valid_uuid(cat_id) else None
        cache[key] = resolved
        return resolved
    except httpx.HTTPError:
        cache[key] = None
        return None


async def fetch_recommendations_with_fallback(
    *,
    kind: Literal["for_me", "similar"],
    user_id: str,
    token: str,
    ai_base_url: str,
    gateway_url: str,
    source_auction_id: str | None = None,
    preferred_category_id: str | None = None,
    limit: int = 10,
    timeout_ms: float | None = None,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """D01 parity helper: 800ms AI budget -> Auction/Product fallback -> fail-closed."""
    if kind == "similar" and not source_auction_id:
        raise ValueError("source_auction_id is required when kind == 'similar'")

    budget_ms = (
        float(timeout_ms)
        if timeout_ms is not None
        else float(load_benchmark_config()["workload"]["clientFallbackBudgetMs"])
    )
    ai_path = (
        "/api/recommendations/for-me"
        if kind == "for_me"
        else f"/api/auctions/{source_auction_id}/similar"
    )
    ai_url = f"{ai_base_url.rstrip('/')}{ai_path}"
    gateway = gateway_url.rstrip("/")

    owns_client = client is None
    http = client or httpx.AsyncClient()
    started = time.perf_counter()
    try:
        fallback_reason: str | None = None
        try:
            ai_res = await asyncio.wait_for(
                http.get(
                    ai_url,
                    headers={"Authorization": f"Bearer {token}"},
                    params={"limit": limit},
                    timeout=budget_ms / 1000.0,
                ),
                timeout=budget_ms / 1000.0,
            )
            if ai_res.status_code == 200:
                body = ai_res.json()
                return {
                    "items": list(body.get("items", [])),
                    "source": str(body.get("source", "hybrid" if kind == "for_me" else "content")),
                    "fallback_used": False,
                    "fallback_reason": None,
                    "duration_ms": round((time.perf_counter() - started) * 1000.0, 3),
                }
            if ai_res.status_code in {400, 401, 403, 404}:
                raise AiClientHttpError(
                    ai_res.status_code, f"AI_HTTP_{ai_res.status_code}", ai_res.text
                )
            fallback_reason = f"ai_http_{ai_res.status_code}"
        except (httpx.TimeoutException, TimeoutError):
            fallback_reason = f"ai_timeout_{int(budget_ms)}ms"
        except httpx.RequestError:
            fallback_reason = "ai_network_error"

        # Confirm source auction existence and target category when kind == "similar".
        target_category_id = preferred_category_id
        category_cache: dict[str, str | None] = {}
        if kind == "similar":
            assert source_auction_id is not None
            try:
                src_res = await http.get(f"{gateway}/api/auctions/{source_auction_id}", timeout=3.0)
                if src_res.status_code == 404:
                    raise AiClientHttpError(404, "SOURCE_AUCTION_NOT_FOUND", src_res.text)
                if src_res.status_code != 200:
                    return {
                        "items": [],
                        "source": "fallback",
                        "fallback_used": True,
                        "fallback_reason": "source_lookup_unavailable",
                        "duration_ms": round((time.perf_counter() - started) * 1000.0, 3),
                    }
                src_data = src_res.json()
                if _is_valid_uuid(src_data.get("categoryId")):
                    target_category_id = str(src_data["categoryId"]).lower()
                elif _is_valid_uuid(src_data.get("productId")):
                    target_category_id = await _resolve_product_category(
                        http, gateway, str(src_data["productId"]), category_cache
                    )
            except httpx.HTTPError:
                return {
                    "items": [],
                    "source": "fallback",
                    "fallback_used": True,
                    "fallback_reason": "source_lookup_unavailable",
                    "duration_ms": round((time.perf_counter() - started) * 1000.0, 3),
                }

        jobs: list[tuple[str, str, str | None]] = []
        if target_category_id:
            jobs.extend(
                [
                    ("ACTIVE", "ending_soon", target_category_id),
                    ("PENDING", "starting_soon", target_category_id),
                ]
            )
        jobs.extend(
            [
                ("ACTIVE", "ending_soon", None),
                ("PENDING", "starting_soon", None),
            ]
        )

        settled = await asyncio.gather(
            *(
                _fetch_all_auction_pages(http, gateway, status=st, sort=srt, category_id=cat)
                for st, srt, cat in jobs
            ),
            return_exceptions=True,
        )
        merged: dict[str, dict[str, Any]] = {}
        ok_jobs = 0
        for result in settled:
            if isinstance(result, BaseException):
                continue
            ok_jobs += 1
            for row in result:
                aid = str(row["id"]).lower()
                merged.setdefault(aid, row)

        if ok_jobs == 0:
            return {
                "items": [],
                "source": "fallback",
                "fallback_used": True,
                "fallback_reason": "upstream_unavailable",
                "duration_ms": round((time.perf_counter() - started) * 1000.0, 3),
            }

        now_ms = datetime.now(UTC).timestamp() * 1000.0
        eligible = [
            row
            for row in merged.values()
            if _is_candidate_eligible(
                row, current_user_id=user_id, now_ms=now_ms, source_auction_id=source_auction_id
            )
        ]

        if target_category_id:
            for row in eligible:
                if not _is_valid_uuid(row.get("categoryId")):
                    resolved = await _resolve_product_category(
                        http, gateway, str(row["productId"]), category_cache
                    )
                    if resolved:
                        row["categoryId"] = resolved

        bid_checks = await asyncio.gather(
            *(_confirm_user_has_not_bid(http, gateway, str(row["id"]), user_id) for row in eligible)
        )
        verified = [row for row, not_bid in zip(eligible, bid_checks, strict=True) if not_bid]

        def _sort_key(row: Mapping[str, Any]) -> tuple[int, float, str]:
            cat_match = (
                0
                if (
                    target_category_id
                    and str(row.get("categoryId", "")).lower() == target_category_id.lower()
                )
                else 1
            )
            end_ms = _parse_iso_ms(row.get("endTime")) or float("inf")
            return (cat_match, end_ms, str(row["id"]).lower())

        ordered = sorted(verified, key=_sort_key)
        total_verified = len(ordered)
        sliced = ordered[: max(0, limit)]
        items = [
            {
                "auctionId": str(row["id"]),
                "score": round(1.0 - idx / total_verified, 6) if total_verified > 0 else 0.0,
            }
            for idx, row in enumerate(sliced)
        ]
        return {
            "items": items,
            "source": "fallback",
            "fallback_used": True,
            "fallback_reason": fallback_reason,
            "duration_ms": round((time.perf_counter() - started) * 1000.0, 3),
        }
    finally:
        if owns_client:
            await http.aclose()


def run_all_benchmarks(
    stack_config: IntegrationStackConfig,
    *,
    seed: int = 42,
    run_id: str | None = None,
    git_commit: str | None = None,
    output_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Run all 4 D01 latency scenarios with real stop/start of ai-service on host."""
    effective_run_id = run_id or str(uuid4())
    effective_commit = git_commit or resolve_git_commit()
    csv_path = output_path or (REPO_ROOT / "results" / "latency.csv")

    wait_for_ai_ready(stack_config, settle_seconds=2.0)
    rec_rows = asyncio.run(
        benchmark_recommendations(
            stack_config,
            seed=seed,
            run_id=effective_run_id,
            git_commit=effective_commit,
        )
    )

    try:
        subprocess.run(stack_config.compose_cmd("stop", "ai-service"), check=True)
        bid_disabled_row = asyncio.run(
            benchmark_bids(
                stack_config,
                ai_state="ai_disabled",
                seed=seed,
                run_id=effective_run_id,
                git_commit=effective_commit,
            )
        )
    finally:
        subprocess.run(stack_config.compose_cmd("start", "ai-service"), check=True)

    wait_for_ai_ready(stack_config, settle_seconds=5.0)
    bid_enabled_row = asyncio.run(
        benchmark_bids(
            stack_config,
            ai_state="ai_enabled",
            seed=seed,
            run_id=effective_run_id,
            git_commit=effective_commit,
            baseline_p95_ms=float(bid_disabled_row["p95_ms"]),
        )
    )

    rows = [*rec_rows, bid_disabled_row, bid_enabled_row]
    write_latency_csv(rows, csv_path)
    validate_latency_csv(csv_path, require_all_passed=True)
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="T-P02 isolated gateway p95 latency runner")
    sub = parser.add_subparsers(dest="command", required=True)

    def _add_common(sub_parser: argparse.ArgumentParser) -> None:
        sub_parser.add_argument("--project", default=None)
        sub_parser.add_argument("--env-file", default=None)
        sub_parser.add_argument("--seed", type=int, default=42)
        sub_parser.add_argument("--run-id", default=None)
        sub_parser.add_argument("--git-commit", default=None)

    p_rec = sub.add_parser("run-recommendations")
    _add_common(p_rec)
    p_rec.add_argument("--source-auction-id", default=None)
    p_rec.add_argument("--out", required=True)

    p_bids = sub.add_parser("run-bids")
    _add_common(p_bids)
    p_bids.add_argument("--ai-state", choices=("ai_disabled", "ai_enabled"), required=True)
    p_bids.add_argument("--baseline-json", default=None)
    p_bids.add_argument("--out", required=True)

    p_csv = sub.add_parser("write-csv")
    p_csv.add_argument("--inputs", nargs="+", required=True)
    p_csv.add_argument("--output", default=str(REPO_ROOT / "results" / "latency.csv"))
    p_csv.add_argument("--no-require-passed", action="store_true")

    p_all = sub.add_parser("run-all")
    _add_common(p_all)
    p_all.add_argument("--output", default=str(REPO_ROOT / "results" / "latency.csv"))

    args = parser.parse_args(argv)

    if args.command == "write-csv":
        all_rows: list[dict[str, Any]] = []
        for item in args.inputs:
            payload = json.loads(Path(item).read_text(encoding="utf-8"))
            if isinstance(payload, list):
                all_rows.extend(payload)
            else:
                all_rows.append(payload)
        out_path = Path(args.output)
        write_latency_csv(all_rows, out_path)
        validate_latency_csv(out_path, require_all_passed=not args.no_require_passed)
        print(out_path.read_text(encoding="utf-8"), end="")
        return 0

    stack_config = load_integration_stack_config(args.project, args.env_file)
    run_id = args.run_id or str(uuid4())
    git_commit = args.git_commit or resolve_git_commit()

    if args.command == "run-recommendations":
        wait_for_ai_ready(stack_config, settle_seconds=1.0)
        rec_rows = asyncio.run(
            benchmark_recommendations(
                stack_config,
                seed=args.seed,
                run_id=run_id,
                git_commit=git_commit,
                source_auction_id=args.source_auction_id,
            )
        )
        out_file = Path(args.out)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(json.dumps(rec_rows, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(rec_rows, indent=2))
        return 0

    if args.command == "run-bids":
        baseline_p95: float | None = None
        if args.baseline_json:
            baseline_data = json.loads(Path(args.baseline_json).read_text(encoding="utf-8"))
            baseline_p95 = float(baseline_data["p95_ms"])
        if args.ai_state == "ai_enabled":
            wait_for_ai_ready(stack_config, settle_seconds=10.0)
        bid_row = asyncio.run(
            benchmark_bids(
                stack_config,
                ai_state=args.ai_state,
                seed=args.seed,
                run_id=run_id,
                git_commit=git_commit,
                baseline_p95_ms=baseline_p95,
            )
        )
        out_file = Path(args.out)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(json.dumps(bid_row, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(bid_row, indent=2))
        return 0

    if args.command == "run-all":
        all_rows = run_all_benchmarks(
            stack_config,
            seed=args.seed,
            run_id=run_id,
            git_commit=git_commit,
            output_path=Path(args.output),
        )
        print(json.dumps(all_rows, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
