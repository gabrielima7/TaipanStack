"""
Resilience Orchestrator — compose multiple patterns into a pipeline.

Provides a fluent builder to combine bulkhead, circuit breaker,
retry, timeout, and fallback into a single execution pipeline.

Execution order: bulkhead → circuit breaker → retry → timeout → fn → fallback.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable
from typing import Generic, ParamSpec, TypeVar, cast

from taipanstack.core.result import Err, Ok, Result
from taipanstack.resilience.adaptive.adaptive_breaker import AdaptiveCircuitBreaker
from taipanstack.resilience.adaptive.adaptive_retry import AdaptiveRetry
from taipanstack.resilience.adaptive.bulkhead import Bulkhead, BulkheadFullError
from taipanstack.resilience.circuit_breaker import (
    CircuitBreaker,
    CircuitBreakerError,
)
from taipanstack.resilience.retry import RetryConfig, calculate_delay

logger = logging.getLogger("taipanstack.resilience.adaptive.orchestrator")

T = TypeVar("T")
E = TypeVar("E", bound=Exception)
P = ParamSpec("P")


class ResilienceOrchestrator(Generic[T]):
    """Compose resilience patterns into a single pipeline.

    Provides a fluent builder API to add patterns in order.
    Execution proceeds through each configured layer.

    Args:
        name: Pipeline name for logging.

    Example:
        >>> orch = (
        ...     ResilienceOrchestrator("api")
        ...     .with_bulkhead(max_concurrent=5)
        ...     .with_circuit_breaker(breaker)
        ...     .with_retry(RetryConfig(max_attempts=3))
        ...     .with_timeout(10.0)
        ...     .with_fallback({"status": "cached"})
        ... )
        >>> result = await orch.execute(call_api, endpoint)

    """

    def __init__(self, name: str = "default") -> None:
        """Initialize the orchestrator.

        Args:
            name: Pipeline name.

        """
        self.name = name
        self._bulkhead: Bulkhead | None = None
        self._breaker: CircuitBreaker | None = None
        self._adaptive_breaker: AdaptiveCircuitBreaker | None = None
        self._retry_config: RetryConfig | None = None
        self._adaptive_retry: AdaptiveRetry | None = None
        self._timeout: float | None = None
        self._fallback_value: T | object = _SENTINEL

    @staticmethod
    def _validate_timeout_param(timeout: float) -> None:
        """Validate timeout parameter."""
        if (
            not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout < 0
        ):
            raise ValueError("timeout must be a finite non-negative number")

    def with_bulkhead(
        self,
        max_concurrent: int = 10,
        max_queue: int = 50,
        timeout: float = 30.0,
    ) -> ResilienceOrchestrator[T]:
        """Add a bulkhead concurrency limiter.

        Args:
            max_concurrent: Max concurrent executions.
            max_queue: Max queued callers.
            timeout: Permit acquisition timeout.

        Returns:
            self for chaining.

        """
        self._validate_timeout_param(timeout)
        self._bulkhead = Bulkhead(
            f"{self.name}-bulkhead",
            max_concurrent=max_concurrent,
            max_queue=max_queue,
            timeout=timeout,
        )
        return self

    def with_circuit_breaker(
        self,
        breaker: CircuitBreaker | AdaptiveCircuitBreaker,
    ) -> ResilienceOrchestrator[T]:
        """Add a circuit breaker.

        Args:
            breaker: Standard or adaptive circuit breaker.

        Returns:
            self for chaining.

        """
        if isinstance(breaker, AdaptiveCircuitBreaker):
            self._adaptive_breaker = breaker
            self._breaker = None
        else:
            self._breaker = breaker
            self._adaptive_breaker = None
        return self

    def with_retry(
        self,
        config: RetryConfig | AdaptiveRetry,
    ) -> ResilienceOrchestrator[T]:
        """Add retry logic.

        Args:
            config: Standard retry config or adaptive retry.

        Returns:
            self for chaining.

        """
        if isinstance(config, AdaptiveRetry):
            self._adaptive_retry = config
            self._retry_config = config.to_retry_config()
        else:
            self._retry_config = config
        return self

    def with_timeout(self, seconds: float) -> ResilienceOrchestrator[T]:
        """Add a timeout.

        Args:
            seconds: Maximum execution time.

        Returns:
            self for chaining.

        """
        self._validate_timeout_param(seconds)
        self._timeout = seconds
        return self

    def with_fallback(self, value: T) -> ResilienceOrchestrator[T]:
        """Add a fallback value for failures.

        Args:
            value: Value to return on failure.

        Returns:
            self for chaining.

        """
        self._fallback_value = value
        return self

    async def _acquire_bulkhead(self, bh: Bulkhead) -> Result[None, Exception]:
        """Attempt to acquire a bulkhead permit, handling timeouts and errors."""
        return await bh._acquire_permit()

    async def _attempt_bulkhead_acquire(
        self,
        bh: Bulkhead,
    ) -> Result[None, Exception]:
        """Attempt to queue and acquire a bulkhead permit."""
        bh._queued += 1
        try:
            acquire_result = await self._acquire_bulkhead(bh)
            if isinstance(acquire_result, Err):
                return Err(acquire_result.unwrap_err())
            return Ok(None)
        finally:
            bh._queued -= 1

    async def _execute_bulkhead_inner(
        self,
        bh: Bulkhead,
        fn: Callable[P, Awaitable[T]],
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> Result[T, Exception]:
        """Execute the inner function while holding the bulkhead permit."""
        bh._active += 1
        try:
            return await self._execute_inner(fn, *args, **kwargs)
        except Exception as exc:
            return self._apply_fallback(Err(exc))
        finally:
            bh._active -= 1
            bh._semaphore.release()

    async def _execute_with_bulkhead(
        self,
        bh: Bulkhead,
        fn: Callable[P, Awaitable[T]],
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> Result[T, Exception]:
        """Execute through the bulkhead layer."""
        if bh.active + bh.queued >= bh._max_concurrent + bh._max_queue:
            result: Result[T, Exception] = Err(
                BulkheadFullError(bh.name, bh._max_concurrent, bh._max_queue),
            )
            return self._apply_fallback(result)

        acquire_result = await self._attempt_bulkhead_acquire(bh)
        if isinstance(acquire_result, Err):
            return self._apply_fallback(cast(Result[T, Exception], acquire_result))

        return await self._execute_bulkhead_inner(bh, fn, *args, **kwargs)

    async def execute(
        self,
        fn: Callable[P, Awaitable[T]],
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> Result[T, Exception]:
        """Execute the function through the resilience pipeline.

        Order: bulkhead → circuit breaker → retry → timeout → fn → fallback.

        Args:
            fn: Async callable to execute.
            *args: Positional arguments.
            **kwargs: Keyword arguments.

        Returns:
            ``Ok(result)`` on success, ``Err`` on failure.

        """
        # Layer 1: Bulkhead — use semaphore directly to avoid double-wrapping
        if self._bulkhead is not None:
            return await self._execute_with_bulkhead(
                self._bulkhead,
                fn,
                *args,
                **kwargs,
            )

        try:
            return await self._execute_inner(fn, *args, **kwargs)
        except Exception as exc:
            return self._apply_fallback(Err(exc))

    def _evaluate_adaptive_breaker(self) -> Err[Exception] | None:
        if (
            self._adaptive_breaker is not None
            and not self._adaptive_breaker.should_allow()
        ):
            return Err(
                CircuitBreakerError(
                    f"Circuit '{self._adaptive_breaker.name}' is open",
                    state=self._adaptive_breaker.state,
                ),
            )
        return None

    def _evaluate_standard_breaker(self) -> Err[Exception] | None:
        if self._breaker is not None and not self._breaker._should_attempt():
            return Err(
                CircuitBreakerError(
                    f"Circuit '{self._breaker.name}' is open",
                    state=self._breaker.state,
                ),
            )
        return None

    def _evaluate_circuit_breaker(self) -> Err[Exception] | None:
        """Check if execution is allowed by the circuit breaker."""
        if self._adaptive_breaker is not None:
            return self._evaluate_adaptive_breaker()
        return self._evaluate_standard_breaker()

    def _record_breaker_success(self) -> None:
        if self._adaptive_breaker is not None:
            self._adaptive_breaker.record_success()
        elif self._breaker is not None:
            self._breaker._record_success()

    def _record_success_outcome(self, attempt: int, elapsed: float = 0.0) -> None:
        """Record a successful execution outcome."""
        self._record_breaker_success()
        if self._adaptive_retry is not None:
            self._adaptive_retry.record_outcome(attempt, True, elapsed)

    def _record_breaker_failure(self, error: Exception) -> None:
        if self._adaptive_breaker is not None:
            self._adaptive_breaker.record_failure(error)
        elif self._breaker is not None:
            self._breaker._record_failure(error)

    def _record_failure_outcome(
        self, error: Exception, attempt: int, elapsed: float = 0.0
    ) -> None:
        """Record a failed execution outcome."""
        self._record_breaker_failure(error)
        if self._adaptive_retry is not None:
            self._adaptive_retry.record_outcome(attempt, False, elapsed)

    def _calculate_retry_delay(self, attempt: int) -> float:
        """Calculate the retry delay for the given attempt."""
        if self._adaptive_retry is not None:
            return self._adaptive_retry.get_delay(attempt)
        if self._retry_config is not None:
            return calculate_delay(attempt, self._retry_config)
        return 0.0

    async def _execute_inner(
        self,
        fn: Callable[P, Awaitable[T]],
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> Result[T, Exception]:
        """Execute through breaker → retry → timeout → fn layers."""
        max_attempts = (
            self._retry_config.max_attempts if self._retry_config is not None else 1
        )
        return await self._execute_with_retries(max_attempts, fn, *args, **kwargs)

    async def _handle_retry_failure(
        self,
        error: Exception,
        attempt: int,
        max_attempts: int,
        last_delay: float = 0.0,
    ) -> tuple[bool, float]:
        self._record_failure_outcome(error, attempt, last_delay)
        if self._retry_config is not None and attempt < max_attempts:
            delay = self._calculate_retry_delay(attempt)
            actual_delay = min(delay, 3600.0)
            await asyncio.sleep(actual_delay)
            return True, actual_delay
        return False, 0.0

    def _handle_circuit_breaker_open(
        self,
        cb_err: Err[Exception],
        attempt: int,
    ) -> Result[T, Exception]:
        """Handle circuit breaker evaluation logic."""
        if attempt == 1:
            return self._apply_fallback(cb_err)
        return cb_err

    async def _execute_single_attempt(
        self,
        attempt: int,
        last_delay: float,
        fn: Callable[P, Awaitable[T]],
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> Result[T, Exception]:
        """Execute a single attempt including timeout."""
        result = await self._execute_with_timeout(fn, *args, **kwargs)
        if isinstance(result, Ok):
            self._record_success_outcome(attempt, last_delay)
        return result

    def _check_circuit_breaker_for_attempt(
        self,
        attempt: int,
    ) -> Result[T, Exception] | None:
        """Evaluate circuit breaker for the current attempt."""
        cb_err = self._evaluate_circuit_breaker()
        if cb_err is not None:
            return self._handle_circuit_breaker_open(cb_err, attempt)
        return None

    def _check_cb_res(
        self, cb_res: Result[T, Exception] | None
    ) -> tuple[bool, Exception, float] | Result[T, Exception] | None:
        if cb_res is not None:
            if isinstance(cb_res, Err):
                return False, cb_res.err_value, 0.0
            return cb_res
        return None

    async def _process_retry_attempt(
        self,
        attempt: int,
        max_attempts: int,
        last_delay: float,
        fn: Callable[P, Awaitable[T]],
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> Result[T, Exception] | tuple[bool, Exception, float]:
        """Process a single retry attempt including circuit breaker check."""
        cb_res = self._check_circuit_breaker_for_attempt(attempt)
        cb_check = self._check_cb_res(cb_res)
        if cb_check is not None:
            return cb_check

        result = await self._execute_single_attempt(
            attempt, last_delay, fn, *args, **kwargs
        )
        if isinstance(result, Ok):
            return result

        last_error = result.err_value
        should_continue, next_delay = await self._handle_retry_failure(
            last_error, attempt, max_attempts, last_delay
        )
        return should_continue, last_error, next_delay

    def _evaluate_retry_outcome(
        self, outcome: Result[T, Exception] | tuple[bool, Exception, float]
    ) -> tuple[bool, Exception, Result[T, Exception] | None, float]:
        if not isinstance(outcome, tuple):
            return True, RuntimeError("Success"), outcome, 0.0

        should_continue, last_error, next_delay = outcome
        return not should_continue, last_error, None, next_delay

    async def _handle_retry_loop_outcome(
        self,
        attempt: int,
        max_attempts: int,
        last_delay: float,
        fn: Callable[P, Awaitable[T]],
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> tuple[bool, Exception, Result[T, Exception] | None, float]:
        outcome = await self._process_retry_attempt(
            attempt, max_attempts, last_delay, fn, *args, **kwargs
        )
        return self._evaluate_retry_outcome(outcome)

    def _check_retry_loop_break(
        self,
        is_finished: bool,
        result: Result[T, Exception] | None,
    ) -> bool:
        return result is not None or is_finished

    async def _execute_retry_loop(
        self,
        max_attempts: int,
        fn: Callable[P, Awaitable[T]],
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> tuple[Result[T, Exception] | None, Exception]:
        last_error: Exception = RuntimeError("Execution failed")
        last_delay: float = 0.0

        for attempt in range(1, max_attempts + 1):
            (
                is_finished,
                last_error,
                result,
                last_delay,
            ) = await self._handle_retry_loop_outcome(
                attempt, max_attempts, last_delay, fn, *args, **kwargs
            )
            if self._check_retry_loop_break(is_finished, result):
                return result, last_error

        return None, last_error

    async def _execute_with_retries(
        self,
        max_attempts: int,
        fn: Callable[P, Awaitable[T]],
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> Result[T, Exception]:
        result, last_error = await self._execute_retry_loop(
            max_attempts, fn, *args, **kwargs
        )
        if result is not None:
            return result
        return self._apply_fallback(Err(last_error))

    async def _run_fn_with_timeout(
        self,
        fn: Callable[P, Awaitable[T]],
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> T | Result[T, Exception]:
        if self._timeout is not None:
            return await asyncio.wait_for(
                fn(*args, **kwargs),
                timeout=self._timeout,
            )
        return await fn(*args, **kwargs)

    def _process_timeout_success_result(
        self,
        result: T | Result[T, Exception],
    ) -> Result[T, Exception]:
        """Process successful results from timeout execution."""
        if isinstance(result, (Ok, Err)):
            return cast(Result[T, Exception], result)
        return Ok(result)

    async def _execute_with_timeout(
        self,
        fn: Callable[P, Awaitable[T]],
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> Result[T, Exception]:
        """Execute fn with optional timeout.

        Args:
            fn: Async callable.
            *args: Positional arguments.
            **kwargs: Keyword arguments.

        Returns:
            ``Ok(result)`` or ``Err``.

        """
        try:
            result = await self._run_fn_with_timeout(fn, *args, **kwargs)
            return self._process_timeout_success_result(result)
        except TimeoutError:
            return Err(
                TimeoutError(
                    f"Pipeline '{self.name}' timed out after {self._timeout}s"
                ),
            )
        except Exception as exc:
            return Err(exc)

    def _apply_fallback(
        self,
        result: Result[T, Exception],
    ) -> Result[T, Exception]:
        """Apply fallback if configured and result is Err.

        Args:
            result: The result to potentially replace.

        Returns:
            Original result or ``Ok(fallback_value)``.

        """
        if isinstance(result, Err) and self._fallback_value is not _SENTINEL:
            return Ok(cast(T, self._fallback_value))
        return result


# Sentinel for distinguishing "no fallback" from "fallback=None"
_SENTINEL = object()
