"""
Rate limiting utilities.

Provides an in-memory token-bucket based rate limiting decorator
for both synchronous and asynchronous functions. The decorator
returns a ``Result`` type encapsulating the original return value
or a ``RateLimitError`` error.
"""

import functools
import inspect
import math
import threading
import time
from collections.abc import Awaitable, Callable
from typing import ParamSpec, Protocol, TypeVar, cast, overload

from taipanstack.core.result import Err, Ok, Result

__all__ = ["RateLimitError", "RateLimiter", "rate_limit"]

P = ParamSpec("P")
T = TypeVar("T")


class RateLimitError(Exception):
    """Exception raised when a rate limit is exceeded."""

    def __init__(self, message: str = "Rate limit exceeded") -> None:
        """Initialize the RateLimitError.

        Args:
            message: The error message to display. Defaults to "Rate limit exceeded".

        """
        super().__init__(message)


def _validate_rate_limit_params(
    max_calls: int,
    time_window: float,
) -> tuple[float, float]:
    """Validate and normalize rate limit capacity and time window."""
    if (
        isinstance(max_calls, bool)
        or isinstance(time_window, bool)
        or not isinstance(max_calls, (int, float))
        or not isinstance(time_window, (int, float))
    ):
        raise ValueError("max_calls and time_window must be finite numbers")  # noqa: TRY004
    try:
        capacity = float(max_calls)
        window = float(time_window)
    except OverflowError as exc:
        raise ValueError("max_calls and time_window must be finite numbers") from exc
    if not math.isfinite(capacity) or not math.isfinite(window):
        raise ValueError("max_calls and time_window must be finite numbers")
    if capacity <= 0 or window <= 0:
        raise ValueError("max_calls and time_window must be > 0.0")
    return capacity, window


class RateLimiter:
    """Thread-safe in-memory token bucket rate limiter."""

    def __init__(self, max_calls: int, time_window: float) -> None:
        """Initialize the token bucket.

        Args:
            max_calls: The maximum number of calls allowed in the time window.
            time_window: The time window in seconds.

        """
        self.capacity: float
        self.time_window: float
        self.capacity, self.time_window = _validate_rate_limit_params(
            max_calls,
            time_window,
        )
        self.tokens: float = self.capacity
        self.last_update: float = time.monotonic()
        self._lock = threading.Lock()

    def consume(self, tokens: float = 1.0) -> bool:
        """Try to consume tokens.

        Args:
            tokens: Number of tokens to consume. Defaults to 1.0.

        Returns:
            True if tokens were consumed (allow), False otherwise (limit exceeded).

        """
        if isinstance(tokens, bool) or not isinstance(tokens, (int, float)):
            return False
        try:
            amount = float(tokens)
        except OverflowError:
            return False
        if not math.isfinite(amount):
            return False
        if amount <= 0:
            return True

        with self._lock:
            now = time.monotonic()
            elapsed = max(0.0, now - self.last_update)
            if elapsed > 0.0:
                self.tokens = min(
                    self.capacity,
                    self.tokens + elapsed * (self.capacity / self.time_window),
                )
                self.last_update = now
            if self.tokens >= amount:
                self.tokens -= amount
                return True
            return False


class RateLimitDecorator(Protocol):
    """Protocol for the rate limit decorator."""

    @overload
    def __call__(
        self,
        func: Callable[P, T],
    ) -> Callable[P, Result[T, RateLimitError]]: ...

    @overload
    def __call__(
        self,
        func: Callable[P, Awaitable[T]],
    ) -> Callable[P, Awaitable[Result[T, RateLimitError]]]: ...


def _async_rate_limit_wrapper(
    func_coro: Callable[P, Awaitable[T]],
    limiter: RateLimiter,
) -> Callable[P, Awaitable[Result[T, RateLimitError]]]:
    @functools.wraps(func_coro)
    async def async_wrapper(
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> Result[T, RateLimitError]:
        if not limiter.consume():
            return Err(RateLimitError())
        return Ok(await func_coro(*args, **kwargs))

    return async_wrapper


def _sync_rate_limit_wrapper(
    func_sync: Callable[P, T],
    limiter: RateLimiter,
) -> Callable[P, Result[T, RateLimitError]]:
    @functools.wraps(func_sync)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> Result[T, RateLimitError]:
        if not limiter.consume():
            return Err(RateLimitError())
        return Ok(func_sync(*args, **kwargs))

    return wrapper


def rate_limit(
    max_calls: int,
    time_window: float,
) -> RateLimitDecorator:
    """Decorate a function to apply rate limiting.

    If the rate limit is exceeded, the wrapped function immediately returns
    an ``Err(RateLimitError)``. Uses an in-memory token bucket strategy.

    Args:
        max_calls: Maximum function executions allowed in the defined window.
        time_window: Time window size in seconds.

    Returns:
        Decorated function returning a ``Result[T, RateLimitError]``.

    Example:
        >>> @rate_limit(max_calls=2, time_window=1.0)
        ... def fetch_data() -> str:
        ...     return "data"
        >>> fetch_data()
        Ok('data')
        >>> fetch_data()
        Ok('data')
        >>> fetch_data()
        Err(RateLimitError('Rate limit exceeded'))

    """
    _validate_rate_limit_params(max_calls, time_window)

    def decorator(
        func: Callable[P, T] | Callable[P, Awaitable[T]],
    ) -> (
        Callable[P, Result[T, RateLimitError]]
        | Callable[P, Awaitable[Result[T, RateLimitError]]]
    ):
        limiter = RateLimiter(max_calls, time_window)

        if inspect.iscoroutinefunction(func):
            func_coro = cast(Callable[P, Awaitable[T]], func)
            return _async_rate_limit_wrapper(func_coro, limiter)

        func_sync = cast(Callable[P, T], func)
        return _sync_rate_limit_wrapper(func_sync, limiter)

    return cast(RateLimitDecorator, decorator)
