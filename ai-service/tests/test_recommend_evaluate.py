import csv
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import numpy as np
import pytest

from app.recommend.content import ProductContent
from app.recommend.evaluate import (
    Listing,
    Query,
    build_queries,
    load_signals,
    metrics,
    run,
    weight_grid,
)
from app.recommend.rank import Candidate, Signal
from app.simulate.recommendation import SimulationConfig, generate_dataset

NOW = datetime(2026, 1, 1, tzinfo=UTC)
USER = UUID(int=1)
SELLER = UUID(int=2)


def test_binary_metrics_and_uuid_tie_break() -> None:
    ids = tuple(UUID(int=i) for i in range(10, 14))
    query = Query(False, ids, np.zeros((4, 5)), np.zeros(4), frozenset((ids[1], ids[3])))
    ndcg, recall = metrics(query, np.asarray([[0.8, 0.3, 0.3, 0.1]]), 2)
    assert ndcg.tolist() == pytest.approx([1 / (1 + np.log2(3))])
    assert recall.tolist() == [0.5]
    ndcg, recall = metrics(query, np.asarray([[0.0, 0.0, 0.0, 0.0]]), 10)
    assert ndcg.tolist() == pytest.approx(
        [(1 / np.log2(3) + 1 / np.log2(5)) / (1 + 1 / np.log2(3))]
    )
    assert recall.tolist() == [1.0]


def listing(number: int) -> Listing:
    auction_id, product_id = UUID(int=number), UUID(int=100 + number)
    starts, ends = NOW + timedelta(hours=6), NOW + timedelta(hours=18)
    price = Decimal("100000")
    return Listing(
        Candidate(auction_id, product_id, SELLER, UUID(int=3), "PENDING", starts, ends, price),
        ProductContent(product_id, "Camera", category_name="Electronics"),
        NOW,
        starts,
        ends,
        price,
        Decimal("5000"),
    )


def test_snapshot_excludes_future_catalog_and_bids_before_cutoff() -> None:
    available, already_bid, own, closed, future = (listing(n) for n in range(10, 15))
    own = replace(own, auction=replace(own.auction, seller_id=USER))
    closed = replace(
        closed,
        published_at=NOW - timedelta(days=1),
        start_at=NOW - timedelta(hours=12),
        end_at=NOW,
    )
    future = replace(future, published_at=NOW + timedelta(seconds=1))
    prior = [Signal(USER, already_bid.auction.auction_id, "bid", NOW - timedelta(seconds=1))]
    events = [
        Signal(USER, item.auction.auction_id, "bid", NOW + timedelta(hours=11))
        for item in (available, already_bid, own, closed, future)
    ]
    events.append(Signal(USER, available.auction.auction_id, "won", NOW + timedelta(hours=18)))
    catalog = [available, already_bid, own, closed]
    (query,) = build_queries(
        catalog + [future], [USER], prior, events, start=NOW, end=NOW + timedelta(days=1)
    )
    (baseline,) = build_queries(catalog, [USER], prior, [], start=NOW, end=NOW + timedelta(days=1))
    assert query.ids == (available.auction.auction_id,)
    assert query.relevant == frozenset(query.ids)
    assert np.array_equal(query.components, baseline.components)
    assert np.array_equal(query.content, baseline.content)


def test_window_validation_and_weight_grid(tmp_path: Path) -> None:
    grid = weight_grid()
    assert grid.shape == (1002, 5)
    assert np.all(grid >= 0) and np.allclose(grid.sum(axis=1), 1)
    path = tmp_path / "events.csv"
    path.write_text(
        "eventId,userId,auctionId,type,occurredAt\n"
        f"e1,{USER},{UUID(int=10)},bid,{NOW.isoformat()}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="outside the declared window"):
        load_signals(path, NOW - timedelta(days=1), NOW)


def test_benchmark_is_repeatable_and_test_labels_cannot_change_weights(tmp_path: Path) -> None:
    data = tmp_path / "r11"
    generate_dataset(SimulationConfig(days=10, users=10, auctions_per_day=9), data)
    first, second, changed = (tmp_path / f"{name}.csv" for name in ("first", "second", "changed"))
    weights = run(data, first, "fixed-commit")
    assert weights == run(data, second, "fixed-commit")
    assert first.read_bytes() == second.read_bytes()
    with first.open(encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 36
    assert {row["method"] for row in rows} == {"popularity", "content_only", "hybrid"}
    assert all(int(row["scored_queries"]) > 0 for row in rows if row["cohort"] == "all")

    test_path = data / "interactions_test.csv"
    raw = test_path.read_text(encoding="utf-8")
    test_path.write_text(
        raw.replace(",bid,", ",view,").replace(",won,", ",view,"), encoding="utf-8"
    )
    assert raw != test_path.read_text(encoding="utf-8")
    assert weights == run(data, changed, "fixed-commit")
    with changed.open(encoding="utf-8") as handle:
        assert all(
            row["scored_queries"] == "0" for row in csv.DictReader(handle) if row["split"] == "test"
        )
