"""
Bulkhead pattern — concurrency isolation via semaphore.

Limits the number of concurrent executions to prevent a single
failing dependency from consuming all available resources.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
from collections.abc import Awaitable, Callable, Coroutine
from typing import ParamSpec, TypeVar

from taipanstack.core.result import Err, Ok, Result

logger = logging.getLogger("taipanstack.resilience.adaptive.bulkhead")

T = TypeVar("T")
P = ParamSpec("P")


class BulkheadFullError(Exception):
    """Raised when the bulkhead queue is at capacity."""

    def __init__(self, name: str, max_concurrent: int, max_queue: int) -> None:
        """Initialize BulkheadFullError.

        Args:
            name: Bulkhead name.
            max_concurrent: Concurrency limit.
            max_queue: Queue limit.

        """
        self.bulkhead_name = name
        self.max_concurrent = max_concurrent
        self.max_queue = max_queue
        super().__init__(
            f"Bulkhead '{name}' is full "
            f"(max_concurrent={max_concurrent}, max_queue={max_queue})",
        )


class Bulkhead:
    """Concurrency limiter using ``asyncio.Semaphore``.

    Limits the number of concurrent executions of a callable.
    Excess callers are queued up to ``max_queue``; beyond that
    a ``BulkheadFullError`` is returned.

    Args:
        name: Identifier for logging.
        max_concurrent: Maximum concurrent executions.
        max_queue: Maximum queued callers beyond concurrent limit.
        timeout: Seconds to wait for a permit before timing out.

    Example:
        >>> bulk = Bulkhead("db", max_concurrent=5, max_queue=10)
        >>> result = await bulk.execute(fetch_data, user_id)

    """

    def __init__(
        self,
        name: str = "default",
        *,
        max_concurrent: int = 10,
        max_queue: int = 50,
        timeout: float = 30.0,
    ) -> None:
        """Initialize the bulkhead.

        Args:
            name: Bulkhead name.
            max_concurrent: Concurrency limit.
            max_queue: Queue limit.
            timeout: Permit acquisition timeout.

        """
        self.name = name
        self._max_concurrent = self._validate_max_concurrent(max_concurrent)
        self._max_queue = self._validate_max_queue(max_queue)
        self._timeout = self._validate_timeout(timeout)
        self._semaphore = asyncio.Semaphore(self._max_concurrent)
        self._queued = 0
        self._active = 0

    @staticmethod
    def _validate_max_concurrent(value: int) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise ValueError("max_concurrent must be an integer >= 1")
        return value

    @staticmethod
    def _validate_max_queue(value: int) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError("max_queue must be an integer >= 0")
        return value

    @staticmethod
    def _validate_timeout(value: float) -> float:
        if (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(value)
            or value < 0
        ):
            raise ValueError("timeout must be a finite non-negative number")
        return float(value)

    @property
    def available_permits(self) -> int:
        """Number of available concurrency permits."""
        return self._max_concurrent - self._active

    @property
    def queued(self) -> int:
        """Number of callers currently waiting in the queue."""
        return self._queued

    @property
    def active(self) -> int:
        """Number of currently executing tasks."""
        return self._active

    async def _cleanup_acquire_task(
        self,
        acquire_task: asyncio.Task[bool],
    ) -> None:
        """Helper to cancel an acquisition task and release semaphore if acquired."""
        acquire_task.cancel()
        # Re-awaiting a failed acquire_task re-raises its original error.
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await acquire_task
        if (
            acquire_task.done()
            and not acquire_task.cancelled()
            and acquire_task.exception() is None
        ):
            self._semaphore.release()

    def _get_acquire_coro(self) -> Result[Coroutine[object, object, bool], Exception]:
        """Attempt to get the semaphore acquire coroutine."""
        try:
            return Ok(self._semaphore.acquire())
        except Exception as e:
            return Err(RuntimeError(f"Resource exhaustion: {e!s}"))

    async def _wait_for_coro(
        self, coro: Coroutine[object, object, bool]
    ) -> Result[None, Exception]:
        """Wait for the acquire task to complete, handling errors and cleanup."""
        acquire_task: asyncio.Task[bool] | None = None
        try:
            acquire_task = asyncio.create_task(coro)
            return await _wait_for_permit_task(
                acquire_task,
                self._timeout,
                self.name,
                self._cleanup_acquire_task,
            )
        except Exception as e:
            if acquire_task is not None:
                await self._cleanup_acquire_task(acquire_task)
            elif asyncio.iscoroutine(coro):
                coro.close()
            return Err(RuntimeError(f"Resource exhaustion: {e!s}"))

    async def _acquire_permit(self) -> Result[None, Exception]:
        """Wait for and acquire a concurrency permit."""
        coro_result = self._get_acquire_coro()
        if isinstance(coro_result, Err):
            return coro_result

        return await self._wait_for_coro(coro_result.unwrap())

    async def _attempt_acquire(self) -> Result[None, Exception]:
        """Attempt to queue and acquire a permit."""
        self._queued += 1
        try:
            permit_result = await self._acquire_permit()
            if isinstance(permit_result, Err):
                return permit_result
            return Ok(None)
        finally:
            self._queued -= 1

    async def _execute_with_permit(
        self,
        fn: Callable[P, Awaitable[T]],
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> Result[T, Exception]:
        """Execute the function within the acquired permit."""
        self._active += 1
        try:
            result = await fn(*args, **kwargs)
            return Ok(result)
        except Exception as exc:
            logger.warning(
                "Bulkhead '%s' execution failed: %s",
                self.name,
                exc,
            )
            return Err(exc)
        finally:
            self._active -= 1
            self._semaphore.release()

    async def execute(
        self,
        fn: Callable[P, Awaitable[T]],
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> Result[T, Exception]:
        """Execute a callable within bulkhead limits.

        Args:
            fn: Async callable to execute.
            *args: Positional arguments for fn.
            **kwargs: Keyword arguments for fn.

        Returns:
            ``Ok(result)`` on success, ``Err`` on failure.

        """
        # Check queue capacity
        if self._active + self._queued >= self._max_concurrent + self._max_queue:
            return Err(
                BulkheadFullError(
                    self.name,
                    self._max_concurrent,
                    self._max_queue,
                ),
            )

        acquire_result = await self._attempt_acquire()
        if isinstance(acquire_result, Err):
            return acquire_result

        return await self._execute_with_permit(fn, *args, **kwargs)


async def _wait_for_permit_task(
    acquire_task: asyncio.Task[bool],
    timeout: float,
    name: str,
    cleanup_func: Callable[[asyncio.Task[bool]], Awaitable[None]],
) -> Result[None, Exception]:
    """Helper to wait for a permit task with timeout and cancellation."""
    try:
        await asyncio.wait_for(
            asyncio.shield(acquire_task),
            timeout=timeout,
        )
        return Ok(None)
    except TimeoutError:
        await cleanup_func(acquire_task)
        return Err(
            TimeoutError(
                f"Bulkhead '{name}' timed out after {timeout}s waiting for permit",
            ),
        )
    except asyncio.CancelledError:
        await cleanup_func(acquire_task)
        raise
