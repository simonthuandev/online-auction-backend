from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from app.recommend.fallback import rank_cold_start, rank_fallback
from app.recommend.rank import Candidate, Signal

NOW = datetime(2026, 12, 21, tzinfo=UTC)


def candidate(number: int, category: int, hours: int) -> Candidate:
    return Candidate(
        UUID(int=number),
        UUID(int=number + 100),
        UUID(int=1),
        UUID(int=category),
        "ACTIVE",
        NOW - timedelta(hours=1),
        NOW + timedelta(hours=hours),
        Decimal(100),
    )


def test_cold_start_uses_decayed_popularity_and_excludes_future_events() -> None:
    first, second = candidate(10, 1, 4), candidate(11, 2, 1)
    events = [
        Signal(UUID(int=5), first.auction_id, "won", NOW),
        Signal(UUID(int=6), second.auction_id, "won", NOW - timedelta(days=14)),
        Signal(UUID(int=6), second.auction_id, "won", NOW + timedelta(seconds=1)),
    ]
    result = rank_cold_start([second, first], events, NOW, 10)
    assert result.source == "cold_start"
    assert [item.auction_id for item in result.items] == [first.auction_id, second.auction_id]
    assert [item.score for item in result.items] == [1.0, 0.5]


def test_fallback_category_before_expiry_and_uuid() -> None:
    same_late, same_early, other = candidate(10, 1, 10), candidate(11, 1, 2), candidate(12, 2, 1)
    tie = candidate(13, 1, 2)
    result = rank_fallback([other, tie, same_late, same_early, other], UUID(int=1), 10)
    assert result.source == "fallback"
    assert [item.auction_id for item in result.items] == [
        same_early.auction_id,
        tie.auction_id,
        same_late.auction_id,
        other.auction_id,
    ]
    assert all(0 <= item.score <= 1 for item in result.items)
