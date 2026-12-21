"""Tests for the cache module."""

import asyncio
import time

import pytest

from taipanstack.core.result import Err, Ok, Result
from taipanstack.utils.cache import cached


def test_utils_cache_cached_sync() -> None:
    """Test standard sync cache."""
    call_count = 0

    @cached(ttl=0.1)
    def compute(val: int, should_fail: bool = False) -> Result[int, ValueError]:
        nonlocal call_count
        call_count += 1
        if should_fail:
            return Err(ValueError("failed"))
        return Ok(val * 2)

    # First call, computes
    assert compute(5) == Ok(10)
    assert call_count == 1

    # Second call, cached
    assert compute(5) == Ok(10)
    assert call_count == 1

    # Different args, computes
    assert compute(6) == Ok(12)
    assert call_count == 2

    # Fails, not cached
    assert isinstance(compute(7, should_fail=True), Err)
    assert call_count == 3
    assert isinstance(compute(7, should_fail=True), Err)
    assert call_count == 4

    # TTL expiration
    time.sleep(0.15)
    assert compute(5) == Ok(10)
    assert call_count == 5


@pytest.mark.asyncio
async def test_utils_cache_cached_async() -> None:
    """Test async cache."""
    call_count = 0

    @cached(ttl=0.1)
    async def compute_async(
        val: int, should_fail: bool = False
    ) -> Result[int, ValueError]:
        nonlocal call_count
        call_count += 1
        await asyncio.sleep(0.01)
        if should_fail:
            return Err(ValueError("failed"))
        return Ok(val * 2)

    assert await compute_async(5) == Ok(10)
    assert call_count == 1

    assert await compute_async(5) == Ok(10)
    assert call_count == 1

    # Test error is not cached and correctly bypasses
    assert isinstance(await compute_async(5, should_fail=True), Err)
    assert call_count == 2

    # TTL expiration
    await asyncio.sleep(0.15)
    assert await compute_async(5) == Ok(10)
    assert call_count == 3


def test_utils_cache_cached_sync_err_branch() -> None:
    call_count = 0

    @cached(ttl=0.1)
    def compute() -> Result[int, ValueError]:
        nonlocal call_count
        call_count += 1
        return Err(ValueError("err"))

    assert isinstance(compute(), Err)
    assert call_count == 1
    assert isinstance(compute(), Err)
    assert call_count == 2


@pytest.mark.asyncio
async def test_utils_cache_cached_async_err_branch_expected() -> None:
    call_count = 0

    @cached(ttl=0.1)
    async def compute() -> Result[int, ValueError]:
        nonlocal call_count
        call_count += 1
        return Err(ValueError("err"))

    assert isinstance(await compute(), Err)
    assert call_count == 1
    assert isinstance(await compute(), Err)
    assert call_count == 2


@pytest.mark.asyncio
async def test_utils_cache_async_cache_stampede_prevention_expected() -> None:
    """Test that multiple concurrent requests for the same key don't stampede."""
    call_count = 0

    @cached(ttl=1.0)
    async def compute_async(val: int) -> Result[int, ValueError]:
        nonlocal call_count
        call_count += 1
        await asyncio.sleep(0.1)
        return Ok(val * 2)

    # Fire 100 concurrent requests with the exact same arguments
    results = await asyncio.gather(*(compute_async(5) for _ in range(100)))

    # All should return Ok(10)
    for result in results:
        assert result == Ok(10)

    # The actual computation should only run EXACTLY once due to locking
    assert call_count == 1


def test_utils_cache_cached_sync_lru_eviction() -> None:
    """Test LRU eviction for sync cache."""
    call_count = 0

    @cached(ttl=60.0, max_size=2)
    def compute(val: int) -> Result[int, ValueError]:
        nonlocal call_count
        call_count += 1
        return Ok(val * 2)

    # Fill cache
    assert compute(1) == Ok(2)
    assert call_count == 1
    assert compute(2) == Ok(4)
    assert call_count == 2

    # Access 1 so 2 becomes least recently used
    assert compute(1) == Ok(2)
    assert call_count == 2

    # Add 3, which should evict 2
    assert compute(3) == Ok(6)
    assert call_count == 3

    # Access 2, should be recomputed
    assert compute(2) == Ok(4)
    assert call_count == 4


@pytest.mark.asyncio
async def test_utils_cache_cached_async_lru_eviction_expected() -> None:
    """Test LRU eviction for async cache."""
    call_count = 0

    @cached(ttl=60.0, max_size=2)
    async def compute_async(val: int) -> Result[int, ValueError]:
        nonlocal call_count
        call_count += 1
        return Ok(val * 2)

    # Fill cache
    assert await compute_async(1) == Ok(2)
    assert call_count == 1
    assert await compute_async(2) == Ok(4)
    assert call_count == 2

    # Access 1 so 2 becomes least recently used
    assert await compute_async(1) == Ok(2)
    assert call_count == 2

    # Add 3, which should evict 2
    assert await compute_async(3) == Ok(6)
    assert call_count == 3

    # Access 2, should be recomputed
    assert await compute_async(2) == Ok(4)
    assert call_count == 4


def test_utils_cache_invalid_max_size() -> None:
    """Test invalid max_size raises ValueError."""
    with pytest.raises(ValueError, match="max_size must be a positive integer"):

        @cached(ttl=1.0, max_size=0)
        def compute_sync(val: int) -> Result[int, ValueError]:
            return Ok(val * 2)

    with pytest.raises(ValueError, match="max_size must be a positive integer"):

        @cached(ttl=1.0, max_size=-1)
        def compute_sync_negative(val: int) -> Result[int, ValueError]:
            return Ok(val * 2)

    with pytest.raises(ValueError, match="max_size must be a positive integer"):

        @cached(ttl=1.0, max_size=1.5)  # type: ignore
        def compute_sync_float(val: int) -> Result[int, ValueError]:
            return Ok(val * 2)

    with pytest.raises(ValueError, match="max_size must be a positive integer"):

        @cached(ttl=1.0, max_size=False)  # type: ignore
        def compute_sync_bool(val: int) -> Result[int, ValueError]:
            return Ok(val * 2)


def test_utils_cache_key_type_tagging_no_collisions() -> None:
    calls: list[object] = []

    @cached(ttl=60.0)
    def identify(val: object) -> Result[tuple[str, object], ValueError]:
        calls.append(val)
        return Ok((type(val).__name__, val))

    assert identify([1, 2]) == Ok(("list", [1, 2]))
    assert identify((1, 2)) == Ok(("tuple", (1, 2)))
    assert identify({"a": 1}) == Ok(("dict", {"a": 1}))
    assert identify([("a", 1)]) == Ok(("list", [("a", 1)]))
    assert identify(True) == Ok(("bool", True))
    assert identify(1) == Ok(("int", 1))
    assert len(calls) == 6


def test_utils_cache_sync_thread_safety() -> None:
    import concurrent.futures

    @cached(ttl=60.0, max_size=8)
    def compute(val: int) -> Result[int, ValueError]:
        return Ok(val * 3)

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(compute, i % 16) for i in range(200)]
        results = [f.result() for f in futures]

    assert all(r == Ok((i % 16) * 3) for i, r in enumerate(results))


def test_utils_cache_sync_ttl_starts_after_call() -> None:
    call_count = 0

    @cached(ttl=0.15)
    def slow_sync(val: int) -> Result[int, ValueError]:
        nonlocal call_count
        call_count += 1
        time.sleep(0.12)
        return Ok(val)

    assert slow_sync(1) == Ok(1)
    assert call_count == 1
    time.sleep(0.06)
    assert slow_sync(1) == Ok(1)
    assert call_count == 1


@pytest.mark.asyncio
async def test_utils_cache_async_ttl_starts_after_call() -> None:
    call_count = 0

    @cached(ttl=0.15)
    async def slow_async(val: int) -> Result[int, ValueError]:
        nonlocal call_count
        call_count += 1
        await asyncio.sleep(0.12)
        return Ok(val)

    assert await slow_async(1) == Ok(1)
    assert call_count == 1
    await asyncio.sleep(0.06)
    assert await slow_async(1) == Ok(1)
    assert call_count == 1


def test_utils_cache_update_existing_key_does_not_evict_other_key() -> None:
    """Overwriting an already-cached key at max_size must not evict an unrelated entry."""
    from taipanstack.utils.cache import _update_cache

    cache: dict[tuple[object, ...], tuple[float, object]] = {
        ("k1",): (100.0, 1),
        ("k2",): (100.0, 2),
    }
    _update_cache(("k2",), Ok(20), cache, max_size=2, now=10.0, ttl=60.0)
    assert len(cache) == 2
    assert ("k1",) in cache
    assert cache[("k2",)][1] == 20


def test_utils_cache_rejects_zero_ttl() -> None:
    """ttl=0 is rejected to avoid storing immediately-expired entries."""
    with pytest.raises(ValueError, match="ttl must be a finite positive number"):
        cached(ttl=0)


def test_utils_cache_qualname_prevents_method_collision() -> None:
    """Two methods with the same __name__ sharing a decorator do not collide."""
    shared = cached(ttl=10.0)

    class ServiceA:
        @staticmethod
        @shared
        def fetch(item_id: int) -> Result[str, Exception]:
            return Ok(f"A:{item_id}")

    class ServiceB:
        @staticmethod
        @shared
        def fetch(item_id: int) -> Result[str, Exception]:
            return Ok(f"B:{item_id}")

    assert ServiceA.fetch(1) == Ok("A:1")
    assert ServiceB.fetch(1) == Ok("B:1")


def test_utils_cache_sync_stampede_prevention() -> None:
    """Concurrent threads hitting a cold key only invoke the function once."""
    import threading

    calls = 0

    @cached(ttl=10.0)
    def slow_compute(x: int) -> Result[int, Exception]:
        nonlocal calls
        calls += 1
        time.sleep(0.05)
        return Ok(x * 2)

    results: list[Result[int, Exception]] = []

    def worker() -> None:
        results.append(slow_compute(21))

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert calls == 1
    assert all(r == Ok(42) for r in results)


def test_utils_cache_func_qualname_fallback() -> None:
    """Fallback to __name__ or 'unknown' when __qualname__ is missing."""
    from taipanstack.utils.cache import _get_func_qualname

    class NamedOnly:
        __name__ = "custom_fn"

    assert _get_func_qualname(NamedOnly()) == "custom_fn"
    assert _get_func_qualname(object()) == "unknown"


def test_utils_cache_huge_int_ttl_raises_value_error() -> None:
    """Huge ints that overflow float conversion raise ValueError."""
    with pytest.raises(ValueError, match="ttl must be a finite positive number"):
        cached(ttl=10**400)


def test_utils_cache_update_purges_expired_before_lru_eviction() -> None:
    """Purging expired entries avoids evicting a live LRU entry."""
    from taipanstack.utils.cache import _update_cache

    cache: dict[tuple[object, ...], tuple[float, object]] = {
        ("live_lru",): (100.0, 1),
        ("expired_new",): (10.0, 2),
    }
    _update_cache(("k3",), Ok(3), cache, max_size=2, now=10.0, ttl=60.0)
    assert ("expired_new",) not in cache
    assert ("live_lru",) in cache
    assert cache[("k3",)][1] == 3
