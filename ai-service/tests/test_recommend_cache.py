from uuid import UUID

from app.recommend.cache import (
    CacheKey,
    RecommendationCache,
    RecommendationItem,
    RecommendationResult,
)


def test_cache_isolates_users_modes_sources_and_limits_and_expires() -> None:
    now = [0.0]
    cache = RecommendationCache(clock=lambda: now[0])
    user, other, source = UUID(int=1), UUID(int=2), UUID(int=3)
    key = CacheKey(user, "for_me", 10)
    result = RecommendationResult((RecommendationItem(UUID(int=4), 0.5),), "hybrid")
    cache.put(key, result)
    assert cache.get(key) == result
    for different in (
        CacheKey(other, "for_me", 10),
        CacheKey(user, "for_me", 5),
        CacheKey(user, "similar", 10, source),
    ):
        assert cache.get(different) is None
    similar = CacheKey(user, "similar", 10, source)
    cache.put(similar, result)
    assert cache.get(CacheKey(user, "similar", 10, UUID(int=5))) is None
    now[0] = 59.99
    assert cache.get(key) == result
    now[0] = 60.0
    assert cache.get(key) is None


def test_cache_capacity_evicts_least_recently_used() -> None:
    cache = RecommendationCache(max_entries=2)
    keys = [CacheKey(UUID(int=i), "for_me", 10) for i in range(3)]
    result = RecommendationResult((), "fallback")
    cache.put(keys[0], result)
    cache.put(keys[1], result)
    assert cache.get(keys[0]) == result
    cache.put(keys[2], result)
    assert cache.get(keys[1]) is None
    assert cache.get(keys[0]) == cache.get(keys[2]) == result
