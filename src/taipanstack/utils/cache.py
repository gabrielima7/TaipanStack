"""
Intelligent Cache decorator.

Provides in-memory caching that respects the Result monad and TTL,
ignoring caching for Err() results.
"""

import asyncio
import functools
import inspect
import math
import threading
import time
from collections.abc import Awaitable, Callable
from typing import ParamSpec, Protocol, TypeAlias, TypeVar, cast, overload

from taipanstack.core.result import Ok, Result

P = ParamSpec("P")
T = TypeVar("T")
E = TypeVar("E", bound=Exception)

MAX_CACHE_KEY_DEPTH = 50

CacheKey: TypeAlias = tuple[object, ...]
CacheValue: TypeAlias = tuple[float, object]
CacheDict: TypeAlias = dict[CacheKey, CacheValue]


def _check_cache(
    cache_key: CacheKey,
    cache: CacheDict,
    now: float,
) -> tuple[bool, object]:
    if cache_key in cache:
        expiry, value = cache[cache_key]
        if now < expiry:
            # Move to end to mark as recently used
            cache[cache_key] = cache.pop(cache_key)
            return True, value
        del cache[cache_key]
    return False, None


def _update_cache(
    cache_key: CacheKey,
    result: Result[T, E],
    cache: CacheDict,
    max_size: int,
    now: float,
    ttl: float,
) -> None:
    if isinstance(result, Ok):
        if cache_key in cache:
            del cache[cache_key]
        elif len(cache) >= max_size:
            # Evict least recently used (first item)
            lru_key = next(iter(cache))
            del cache[lru_key]
        cache[cache_key] = (now + ttl, result.ok_value)


def _hash_sequence(
    val: tuple[object, ...] | list[object], depth: int
) -> tuple[str, tuple[object, ...]]:
    tag = "__list__" if isinstance(val, list) else "__tuple__"
    return (tag, tuple(_make_hashable(item, depth) for item in val))


def _hash_dict(val: dict[object, object], depth: int) -> tuple[str, tuple[object, ...]]:
    items = [
        (_make_hashable(k, depth), _make_hashable(v, depth)) for k, v in val.items()
    ]
    items.sort(key=lambda item: (type(item[0]).__name__, repr(item[0])))  # type: ignore[misc]
    return ("__dict__", tuple(items))


def _hash_set(val: set[object], depth: int) -> tuple[str, frozenset[object]]:
    return ("__set__", frozenset(_make_hashable(item, depth) for item in val))


def _dispatch_hashable(val: object, depth: int) -> object:
    if isinstance(val, bool):
        return ("__bool__", val)
    if isinstance(val, (tuple, list)):
        return _hash_sequence(val, depth + 1)
    if isinstance(val, dict):
        return _hash_dict(val, depth + 1)
    if isinstance(val, set):
        return _hash_set(val, depth + 1)
    hash(val)
    return val


def _make_hashable(val: object, depth: int = 0) -> object:
    if depth > MAX_CACHE_KEY_DEPTH:
        msg = f"Cache key too deeply nested (max depth {MAX_CACHE_KEY_DEPTH})"
        raise ValueError(msg)

    return _dispatch_hashable(val, depth)


def _get_func_qualname(func: object) -> str:
    qualname: object = getattr(func, "__qualname__", None)
    if isinstance(qualname, str) and qualname:
        return qualname
    name: object = getattr(func, "__name__", None)
    return name if isinstance(name, str) and name else "unknown"


def _get_cache_key(
    func_name: str,
    args: tuple[object, ...],
    kwargs: dict[str, object],
) -> CacheKey:
    hashable_args = tuple(_make_hashable(arg) for arg in args)
    hashable_kwargs = tuple(
        sorted((k, _make_hashable(v)) for k, v in kwargs.items()),
    )
    return (func_name, hashable_args, hashable_kwargs)


def _is_valid_ttl_type(ttl: float) -> bool:
    return isinstance(ttl, (int, float)) and not isinstance(ttl, bool)


def _is_valid_ttl_value(ttl: float) -> bool:
    return math.isfinite(ttl) and ttl > 0


def _validate_ttl(ttl: float) -> None:
    if not _is_valid_ttl_type(ttl) or not _is_valid_ttl_value(ttl):
        raise ValueError("ttl must be a finite positive number")


def _validate_max_size(max_size: int) -> None:
    if not isinstance(max_size, int) or isinstance(max_size, bool) or max_size <= 0:
        raise ValueError("max_size must be a positive integer")


def _validate_ttl_max_size(ttl: float, max_size: int) -> None:
    _validate_ttl(ttl)
    _validate_max_size(max_size)


def _get_or_create_lock(
    cache_key: CacheKey,
    locks: dict[CacheKey, asyncio.Lock],
    lock_waiters: dict[CacheKey, int],
) -> asyncio.Lock:
    if cache_key not in locks:
        locks[cache_key] = asyncio.Lock()
        lock_waiters[cache_key] = 0

    lock_waiters[cache_key] += 1
    return locks[cache_key]


def _release_lock(
    cache_key: CacheKey,
    locks: dict[CacheKey, asyncio.Lock],
    lock_waiters: dict[CacheKey, int],
) -> None:
    lock_waiters[cache_key] -= 1
    if lock_waiters[cache_key] == 0:
        locks.pop(cache_key, None)
        lock_waiters.pop(cache_key, None)


def _execute_cached_async_wrapper(
    func: Callable[P, Awaitable[Result[T, E]]],
    cache: CacheDict,
    locks: dict[CacheKey, asyncio.Lock],
    lock_waiters: dict[CacheKey, int],
    max_size: int,
    ttl: float,
) -> Callable[P, Awaitable[Result[T, E]]]:
    @functools.wraps(func)
    async def async_wrapper(*args: P.args, **kwargs: P.kwargs) -> Result[T, E]:
        cache_key = _get_cache_key(
            _get_func_qualname(func),
            cast(tuple[object, ...], args),
            cast(dict[str, object], kwargs),
        )

        # Check cache before acquiring lock
        now = time.monotonic()
        hit, value = _check_cache(cache_key, cache, now)
        if hit:
            return Ok(cast(T, value))

        lock = _get_or_create_lock(cache_key, locks, lock_waiters)

        try:
            async with lock:
                # Double-check cache after acquiring lock
                now = time.monotonic()
                hit, value = _check_cache(cache_key, cache, now)
                if hit:
                    return Ok(cast(T, value))

                result = await func(*args, **kwargs)

                now = time.monotonic()
                _update_cache(cache_key, result, cache, max_size, now, ttl)
                return result
        finally:
            _release_lock(cache_key, locks, lock_waiters)

    return async_wrapper


def _acquire_sync_key_lock(
    cache_key: CacheKey,
    sync_locks: dict[CacheKey, threading.Lock],
    sync_waiters: dict[CacheKey, int],
) -> threading.Lock:
    if cache_key not in sync_locks:
        sync_locks[cache_key] = threading.Lock()
        sync_waiters[cache_key] = 0
    sync_waiters[cache_key] += 1
    return sync_locks[cache_key]


def _release_sync_key_lock(
    cache_key: CacheKey,
    sync_locks: dict[CacheKey, threading.Lock],
    sync_waiters: dict[CacheKey, int],
) -> None:
    sync_waiters[cache_key] -= 1
    if sync_waiters[cache_key] == 0:
        sync_locks.pop(cache_key, None)
        sync_waiters.pop(cache_key, None)


def _execute_cached_sync_wrapper(
    func: Callable[P, Result[T, E]],
    cache: CacheDict,
    lock: threading.Lock,
    sync_locks: dict[CacheKey, threading.Lock],
    sync_waiters: dict[CacheKey, int],
    max_size: int,
    ttl: float,
) -> Callable[P, Result[T, E]]:
    @functools.wraps(func)
    def sync_wrapper(*args: P.args, **kwargs: P.kwargs) -> Result[T, E]:
        cache_key = _get_cache_key(
            _get_func_qualname(func),
            cast(tuple[object, ...], args),
            cast(dict[str, object], kwargs),
        )
        with lock:
            now = time.monotonic()
            hit, value = _check_cache(cache_key, cache, now)
            if hit:
                return Ok(cast(T, value))
            key_lock = _acquire_sync_key_lock(cache_key, sync_locks, sync_waiters)

        try:
            with key_lock:
                with lock:
                    now = time.monotonic()
                    hit, value = _check_cache(cache_key, cache, now)
                    if hit:
                        return Ok(cast(T, value))

                result = func(*args, **kwargs)

                with lock:
                    now = time.monotonic()
                    _update_cache(cache_key, result, cache, max_size, now, ttl)
                return result
        finally:
            with lock:
                _release_sync_key_lock(cache_key, sync_locks, sync_waiters)

    return sync_wrapper


class CacheDecorator(Protocol):
    """Protocol for the cache decorator."""

    @overload
    def __call__(
        self,
        func: Callable[P, Result[T, E]],
    ) -> Callable[P, Result[T, E]]: ...

    @overload
    def __call__(
        self,
        func: Callable[P, Awaitable[Result[T, E]]],
    ) -> Callable[P, Awaitable[Result[T, E]]]: ...


def cached(ttl: float, max_size: int = 1024) -> CacheDecorator:
    """Cache the Ok() results of a function for a given TTL.

    Err() results are not cached. Supports both async and sync functions.
    Implements LRU (Least Recently Used) eviction when max_size is reached.

    Args:
        ttl: Time to live in seconds.
        max_size: Maximum number of elements to store in the cache.

    Returns:
        Decorator function.

    """
    _validate_ttl_max_size(ttl, max_size)

    _cache: CacheDict = {}
    _locks: dict[CacheKey, asyncio.Lock] = {}
    _lock_waiters: dict[CacheKey, int] = {}
    _sync_lock = threading.Lock()
    _sync_key_locks: dict[CacheKey, threading.Lock] = {}
    _sync_key_waiters: dict[CacheKey, int] = {}

    def decorator(
        func: Callable[P, Result[T, E]] | Callable[P, Awaitable[Result[T, E]]],
    ) -> Callable[P, Result[T, E]] | Callable[P, Awaitable[Result[T, E]]]:
        if inspect.iscoroutinefunction(func):
            func_coro = cast(Callable[P, Awaitable[Result[T, E]]], func)
            return _execute_cached_async_wrapper(
                func_coro, _cache, _locks, _lock_waiters, max_size, ttl
            )

        func_sync = cast(Callable[P, Result[T, E]], func)
        return _execute_cached_sync_wrapper(
            func_sync,
            _cache,
            _sync_lock,
            _sync_key_locks,
            _sync_key_waiters,
            max_size,
            ttl,
        )

    return cast(CacheDecorator, decorator)
