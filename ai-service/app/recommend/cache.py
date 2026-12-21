"""Bounded process-local recommendation cache with per-user isolation."""

import math
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic
from typing import Literal
from uuid import UUID

Source = Literal["hybrid", "cold_start", "content", "fallback"]


@dataclass(frozen=True)
class RecommendationItem:
    auction_id: UUID
    score: float


@dataclass(frozen=True)
class RecommendationResult:
    items: tuple[RecommendationItem, ...]
    source: Source


@dataclass(frozen=True)
class CacheKey:
    user_id: UUID
    mode: Literal["for_me", "similar"]
    limit: int
    source_auction_id: UUID | None = None


class RecommendationCache:
    def __init__(
        self,
        ttl_seconds: float = 60,
        max_entries: int = 1024,
        *,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if not math.isfinite(ttl_seconds) or ttl_seconds <= 0 or max_entries < 1:
            raise ValueError("TTL and capacity must be positive")
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._clock = clock
        self._entries: OrderedDict[CacheKey, tuple[float, RecommendationResult]] = OrderedDict()

    def get(self, key: CacheKey) -> RecommendationResult | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        expires, result = entry
        if self._clock() >= expires:
            self._entries.pop(key, None)
            return None
        self._entries.move_to_end(key)
        return result

    def put(self, key: CacheKey, result: RecommendationResult) -> None:
        now = self._clock()
        for expired in [key for key, (expires, _) in self._entries.items() if expires <= now]:
            self._entries.pop(expired)
        self._entries[key] = (now + self.ttl_seconds, result)
        self._entries.move_to_end(key)
        while len(self._entries) > self.max_entries:
            self._entries.popitem(last=False)

    def discard(self, key: CacheKey) -> None:
        self._entries.pop(key, None)
