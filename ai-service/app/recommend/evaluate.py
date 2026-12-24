"""Offline temporal recommendation benchmark for the R11 simulator."""

import argparse
import csv
import hashlib
import json
import subprocess
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import combinations
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

import numpy as np
from numpy.typing import NDArray

from app.recommend.content import ProductContent, build_product_vectors
from app.recommend.interactions import decayed_weight
from app.recommend.rank import (
    DEFAULT_WEIGHTS,
    Candidate,
    Signal,
    Weights,
    _cosine,
    eligible,
    profiles_at,
    rank_auctions,
)
from app.simulate.recommendation import stable_id

KS = (5, 10)
MATRIX_COLUMNS = tuple(asdict(DEFAULT_WEIGHTS))
F64 = NDArray[np.float64]


@dataclass(frozen=True)
class Listing:
    auction: Candidate
    product: ProductContent
    published_at: datetime
    start_at: datetime
    end_at: datetime
    starting_price: Decimal
    increment: Decimal


@dataclass(frozen=True)
class Query:
    cold: bool
    ids: tuple[UUID, ...]  # UUID order supplies a consistent tie-break to every model.
    components: F64
    content: F64
    relevant: frozenset[UUID]


def _time(value: str) -> datetime:
    time = datetime.fromisoformat(value)
    if time.utcoffset() is None:
        raise ValueError(f"Timestamp must carry a UTC offset: {value}")
    return time.astimezone(UTC)


def _rows(path: Path) -> Iterator[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        yield from csv.DictReader(handle)


def load_catalog(path: Path) -> list[Listing]:
    catalog = []
    for row in _rows(path):
        auction_id, product_id, seller_id = (
            UUID(row[field]) for field in ("auctionId", "productId", "sellerId")
        )
        category = row["category"].strip()
        start, end = _time(row["startTime"]), _time(row["endTime"])
        price = Decimal(row["startingPrice"])
        catalog.append(
            Listing(
                Candidate(
                    auction_id,
                    product_id,
                    seller_id,
                    uuid5(NAMESPACE_URL, f"r11-category:{category}") if category else None,
                    "PENDING",
                    start,
                    end,
                    price,
                ),
                ProductContent(
                    product_id,
                    row["title"],
                    row["description"],
                    category,
                    condition=row["condition"],
                ),
                _time(row["publishedAt"]),
                start,
                end,
                price,
                Decimal(row["bidIncrement"]),
            )
        )
    if len({item.auction.auction_id for item in catalog}) != len(catalog):
        raise ValueError("Duplicate auction in R11 catalog")
    return catalog


def load_signals(path: Path, start: datetime | None, end: datetime) -> list[Signal]:
    signals = []
    seen: set[str] = set()
    for row in _rows(path):
        occurred = _time(row["occurredAt"])
        if (start is not None and occurred < start) or occurred >= end:
            raise ValueError(f"Interaction outside the declared window in {path.name}")
        if row["eventId"] in seen:
            raise ValueError(f"Duplicate interaction in {path.name}")
        seen.add(row["eventId"])
        signals.append(Signal(UUID(row["userId"]), UUID(row["auctionId"]), row["type"], occurred))
    return signals


def build_queries(
    catalog: list[Listing],
    users: list[UUID],
    prior: list[Signal],
    window: list[Signal],
    *,
    start: datetime,
    end: datetime,
) -> list[Query]:
    queries = []
    day = timedelta(days=1)
    for offset in range((end - start + day - timedelta(microseconds=1)) // day):
        now = start + offset * day
        cutoff = min(now + day, end)
        visible = [item for item in catalog if item.published_at <= now]
        visible_ids = {item.auction.auction_id for item in visible}
        signals = [
            item
            for item in (*prior, *window)
            if item.occurred_at < now and item.auction_id in visible_ids
        ]
        bid_counts = Counter(item.auction_id for item in signals if item.kind == "bid")
        history = {}
        for item in visible:
            status = (
                "PENDING" if now < item.start_at else ("ACTIVE" if now < item.end_at else "ENDED")
            )
            history[item.auction.auction_id] = replace(
                item.auction,
                status=status,
                price=item.starting_price
                + max(0, bid_counts[item.auction.auction_id] - 1) * item.increment,
            )
        vectors = build_product_vectors(item.product for item in visible)
        by_user: dict[UUID, list[Signal]] = defaultdict(list)
        labels: dict[UUID, set[UUID]] = defaultdict(set)
        for signal in signals:
            by_user[signal.user_id].append(signal)
        for event in window:
            if now <= event.occurred_at < cutoff and event.kind in {"bid", "won"}:
                labels[event.user_id].add(event.auction_id)

        for user in users:
            own = by_user[user]
            bid_ids = {item.auction_id for item in own if item.kind == "bid"}
            candidates = [row for row in history.values() if eligible(row, user, now, bid_ids)]
            rows = sorted(
                rank_auctions(
                    user,
                    candidates,
                    history,
                    signals,
                    vectors,
                    profiles_at(user, history, own, now),
                    now=now,
                    confirmed_bid_ids=bid_ids,
                    limit=len(candidates),
                ),
                key=lambda row: row.auction_id,
            )
            preference: dict[str, float] = defaultdict(float)
            for signal in own:
                weight = decayed_weight(signal.kind, signal.occurred_at, now)
                for term, value in vectors[history[signal.auction_id].product_id].items():
                    preference[term] += weight * value
            ids = tuple(row.auction_id for row in rows)
            queries.append(
                Query(
                    not own,
                    ids,
                    np.asarray(
                        [
                            (row.content, row.collaborative, row.popularity, row.urgency, row.price)
                            for row in rows
                        ],
                        dtype=np.float64,
                    ).reshape(-1, len(MATRIX_COLUMNS)),
                    np.asarray(
                        [_cosine(preference, vectors[history[aid].product_id]) for aid in ids],
                        dtype=np.float64,
                    ),
                    frozenset(labels[user].intersection(ids)),
                )
            )
    return queries


def weight_grid() -> F64:
    # Four separators distribute ten units among five nonnegative components.
    rows = [
        tuple((end - start - 1) / 10 for start, end in zip((-1, *bars), (*bars, 14), strict=True))
        for bars in combinations(range(14), 4)
    ]
    rows.append(tuple(asdict(DEFAULT_WEIGHTS).values()))
    return np.asarray(rows, dtype=np.float64)


def metrics(query: Query, scores: F64, k: int) -> tuple[F64, F64]:
    """Return binary NDCG and Recall for each score row, with one row per model."""
    order = np.argsort(-scores, axis=1, kind="stable")[:, :k]
    relevance = np.asarray([auction in query.relevant for auction in query.ids])
    hits = relevance[order]
    discount = 1 / np.log2(np.arange(2, hits.shape[1] + 2, dtype=np.float64))
    ideal = discount[: len(query.relevant)].sum()
    return (hits * discount).sum(axis=1) / ideal, hits.sum(axis=1) / len(query.relevant)


def tune_weights(validation: list[Query]) -> Weights:
    grid = weight_grid()
    ndcg, recall = np.zeros(len(grid)), np.zeros(len(grid))
    usable = [item for item in validation if item.relevant and not item.cold]
    if not usable:
        raise ValueError("Validation has no warm-start queries with eligible relevant auctions")
    for query in usable:
        scores = np.einsum("wc,ic->wi", grid, query.components)
        n, r = metrics(query, scores, 10)
        ndcg += n
        recall += r
    validation_scores = list(zip(ndcg.tolist(), recall.tolist(), strict=True))
    best = max(
        range(len(grid)),
        key=lambda i: (round(validation_scores[i][0], 12), round(validation_scores[i][1], 12), -i),
    )
    return Weights(*grid[best].tolist())


def report_rows(split: str, queries: list[Query], weights: Weights) -> Iterator[dict[str, Any]]:
    vector = np.asarray(tuple(asdict(weights).values()))
    for cohort, subset in (
        ("all", queries),
        ("warm", [query for query in queries if not query.cold]),
        ("cold", [query for query in queries if query.cold]),
    ):
        usable = [item for item in subset if item.relevant]
        for k in KS:
            ndcg, recall = np.zeros(3), np.zeros(3)
            for query in usable:
                popularity = query.components[:, 2]
                scores = np.stack(
                    (
                        popularity,
                        popularity if query.cold else query.content,
                        popularity
                        if query.cold
                        else np.einsum("c,ic->i", vector, query.components),
                    )
                )
                n, r = metrics(query, scores, k)
                ndcg += n
                recall += r
            for i, method in enumerate(("popularity", "content_only", "hybrid")):
                yield {
                    "split": split,
                    "cohort": cohort,
                    "method": method,
                    "k": k,
                    "ndcg": f"{ndcg[i] / len(usable):.8f}" if usable else "",
                    "recall": f"{recall[i] / len(usable):.8f}" if usable else "",
                    "queries": len(subset),
                    "scored_queries": len(usable),
                    "empty_candidates": sum(not item.ids for item in subset),
                    "no_relevant": len(subset) - len(usable),
                    "weights": json.dumps(asdict(weights), separators=(",", ":"))
                    if method == "hybrid"
                    else "",
                }


def run(data: Path, out: Path, commit: str) -> Weights:
    manifest_path = data / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    catalog_path = data / "auctions.csv"
    paths = {split: data / f"interactions_{split}.csv" for split in ("train", "validation", "test")}
    catalog = load_catalog(catalog_path)
    bounds = manifest["splitStartsAt"]
    start, validation_at, test_at = (_time(bounds[key]) for key in ("train", "validation", "test"))
    end = start + timedelta(days=manifest["days"])
    users = [UUID(stable_id(manifest["seed"], "user", str(i))) for i in range(manifest["users"])]
    cold_entrants = {UUID(value) for value in manifest["coldStartUserIds"]}
    train = load_signals(paths["train"], None, validation_at)
    validation = load_signals(paths["validation"], validation_at, test_at)
    validation_queries = build_queries(
        catalog,
        [user for user in users if user not in cold_entrants],
        train,
        validation,
        start=validation_at,
        end=test_at,
    )
    weights = tune_weights(validation_queries)
    # Test labels are read only after freezing the selection made on validation.
    test = load_signals(paths["test"], test_at, end)
    test_queries = build_queries(
        catalog,
        users,
        train + validation,
        test,
        start=test_at,
        end=end,
    )
    digest = hashlib.sha256()
    for path in (manifest_path, catalog_path, *paths.values()):
        digest.update(path.name.encode("utf-8"))
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    rows = [
        {
            **row,
            "window_start": left.isoformat(),
            "window_end": right.isoformat(),
            "seed": manifest["seed"],
            "commit": commit,
            "data_sha256": digest.hexdigest(),
        }
        for split, queries, left, right in (
            ("validation", validation_queries, validation_at, test_at),
            ("test", test_queries, test_at, end),
        )
        for row in report_rows(split, queries, weights)
    ]
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return weights


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True, help="R11 output directory")
    parser.add_argument("--out", type=Path, required=True, help="Metrics CSV path")
    args = parser.parse_args()
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    print(json.dumps(asdict(run(args.data, args.out, commit))))


if __name__ == "__main__":
    main()
