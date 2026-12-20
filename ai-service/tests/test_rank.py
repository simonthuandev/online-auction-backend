import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from app.recommend.rank import (
    Candidate,
    ProfileSignal,
    Signal,
    Weights,
    _confirm_no_bid,
    eligible,
    profiles_at,
    rank_auctions,
)

NOW = datetime(2026, 12, 20, tzinfo=UTC)
USER = UUID(int=1)
OTHER = UUID(int=2)
SELLER = UUID(int=3)
CATEGORY = UUID(int=4)


def candidate(
    number: int,
    *,
    status: str = "ACTIVE",
    seller: UUID | None = SELLER,
    starts: datetime | None = None,
    ends: datetime | None = NOW + timedelta(hours=2),
    price: str = "100000",
) -> Candidate:
    return Candidate(
        UUID(int=number),
        UUID(int=100 + number),
        seller,
        CATEGORY,
        status,
        starts,
        ends,
        Decimal(price),
    )


def test_eligibility_boundaries_and_exclusions() -> None:
    assert eligible(candidate(10), USER, NOW, set())
    assert eligible(
        candidate(11, status="PENDING", starts=NOW + timedelta(hours=24)), USER, NOW, set()
    )
    assert not eligible(candidate(12, status="PENDING", starts=NOW), USER, NOW, set())
    assert not eligible(
        candidate(13, status="PENDING", starts=NOW + timedelta(hours=24, seconds=1)),
        USER,
        NOW,
        set(),
    )
    assert not eligible(candidate(14, ends=NOW), USER, NOW, set())
    assert not eligible(candidate(15, seller=USER), USER, NOW, set())
    assert not eligible(candidate(16, seller=None), USER, NOW, set())
    assert not eligible(candidate(17, status="ENDED"), USER, NOW, set())
    assert not eligible(candidate(18), USER, NOW, {UUID(int=18)})


def test_all_five_scores_and_bid_filter_are_applied() -> None:
    shared = candidate(20, ends=NOW - timedelta(days=1))
    better = candidate(21, ends=NOW + timedelta(hours=1))
    worse = candidate(22, ends=NOW + timedelta(hours=20), price="900000")
    own = candidate(23, seller=USER)
    bid = candidate(24)
    vectors = {
        shared.product_id: {"watch": 1.0},
        better.product_id: {"watch": 1.0},
        worse.product_id: {"phone": 1.0},
    }
    events = [
        Signal(USER, shared.auction_id, "watch", NOW - timedelta(days=1)),
        Signal(OTHER, shared.auction_id, "watch", NOW - timedelta(days=1)),
        Signal(OTHER, better.auction_id, "bid", NOW - timedelta(hours=1)),
        Signal(OTHER, worse.auction_id, "view", NOW - timedelta(hours=1)),
        Signal(USER, bid.auction_id, "bid", NOW - timedelta(hours=1)),
        Signal(OTHER, worse.auction_id, "won", NOW + timedelta(hours=1)),
    ]
    results = rank_auctions(
        USER,
        [better, worse, own, bid],
        {item.auction_id: item for item in (shared, better, worse, own, bid)},
        events,
        vectors,
        [ProfileSignal(CATEGORY, 4.0, 100000)],
        now=NOW,
        confirmed_bid_ids=set(),
    )
    assert [row.auction_id for row in results] == [better.auction_id, worse.auction_id]
    first, second = results
    assert first.content > second.content
    assert first.collaborative > second.collaborative
    assert first.popularity > second.popularity
    assert first.urgency > second.urgency
    assert first.price > second.price
    assert all(
        0 <= value <= 1
        for row in results
        for value in (
            row.score,
            row.content,
            row.collaborative,
            row.popularity,
            row.urgency,
            row.price,
        )
    )


def test_no_history_and_stable_tie_order() -> None:
    a, b = candidate(30), candidate(31)
    results = rank_auctions(
        USER,
        [b, a, b],
        {},
        [],
        {},
        [],
        now=NOW,
        confirmed_bid_ids=set(),
    )
    assert [row.auction_id for row in results] == [a.auction_id, b.auction_id]
    assert all(
        row.content == row.collaborative == row.popularity == row.price == 0 for row in results
    )


def test_weight_validation_and_limit() -> None:
    with pytest.raises(ValueError, match="sum to one"):
        Weights(content=0.4)
    with pytest.raises(ValueError, match="nonnegative"):
        Weights(content=-0.1, collaborative=0.7)
    with pytest.raises(ValueError, match="limit"):
        rank_auctions(USER, [], {}, [], {}, [], now=NOW, confirmed_bid_ids=set(), limit=-1)


def test_profile_uses_current_metadata_and_time_cutoff() -> None:
    item = candidate(50)
    history = {item.auction_id: item}
    signals = [
        Signal(USER, item.auction_id, "won", NOW - timedelta(days=14)),
        Signal(USER, item.auction_id, "won", NOW + timedelta(seconds=1)),
    ]
    assert profiles_at(USER, history, signals, NOW) == [ProfileSignal(CATEGORY, 2.5, 100000)]


@pytest.mark.parametrize(
    "case", ["null", "short", "uppercase", "wrong_auction", "duplicate", "valid"]
)
def test_bid_confirmation_rejects_uncertain_pages(case: str) -> None:
    auction = candidate(60).auction_id
    user = UUID("abcdef00-0000-4000-8000-000000000001")
    row = {"id": str(UUID(int=99)), "auctionId": str(auction), "bidderId": str(OTHER)}
    items = [row]
    total = 1
    if case == "null":
        row["bidderId"] = None
    elif case == "short":
        total = 50
    elif case == "uppercase":
        row["bidderId"] = str(user).upper()
    elif case == "wrong_auction":
        row["auctionId"] = str(UUID(int=100))
    elif case == "duplicate":
        items = [row, row]
        total = 2
    client = AsyncMock()
    client.list_bids.return_value = {"items": items, "total": total, "page": 1, "pageSize": 100}
    assert asyncio.run(_confirm_no_bid(client, auction, user)) == (case == "valid")


def test_bid_confirmation_checks_second_page() -> None:
    auction = candidate(61).auction_id
    first = [
        {"id": str(UUID(int=index)), "auctionId": str(auction), "bidderId": str(OTHER)}
        for index in range(100)
    ]
    last = {"id": str(UUID(int=100)), "auctionId": str(auction), "bidderId": str(USER)}
    client = AsyncMock()
    client.list_bids.side_effect = [
        {"items": first, "total": 101, "page": 1, "pageSize": 100},
        {"items": [last], "total": 101, "page": 2, "pageSize": 100},
    ]
    assert not asyncio.run(_confirm_no_bid(client, auction, USER))
