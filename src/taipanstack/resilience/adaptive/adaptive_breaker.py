"""
Adaptive Circuit Breaker — auto-tunes failure threshold via rolling window.

Unlike standard Circuit Breakers that use static absolute failure counts,
the AdaptiveCircuitBreaker opens its circuit ONLY when the error rate
exceeds a target percentage in a rolling window of recent calls AND a
minimum throughput of requests has been met.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import deque
from dataclasses import dataclass

from taipanstack.resilience.circuit_breaker import CircuitState

logger = logging.getLogger("taipanstack.resilience.adaptive.breaker")


def _build_adaptive_metrics(
    window: deque[bool], state: CircuitState
) -> AdaptiveMetrics:
    total = len(window)
    errors = sum(1 for ok in window if not ok)
    error_rate = errors / total if total > 0 else 0.0
    return AdaptiveMetrics(
        success_rate=1.0 - error_rate,
        error_rate=error_rate,
        total_calls=total,
        error_count=errors,
        state=state,
    )


@dataclass(frozen=True)
class AdaptiveMetrics:
    """Snapshot of adaptive circuit breaker metrics.

    Attributes:
        success_rate: Current success rate (0.0 - 1.0).
        error_rate: Current error rate (0.0 - 1.0).
        total_calls: Total calls in the window.
        error_count: Errors in the window.
        state: Current circuit state.

    """

    success_rate: float
    error_rate: float
    total_calls: int
    error_count: int
    state: CircuitState


class AdaptiveCircuitBreaker:
    """Circuit breaker that opens based on an error rate percentage.

    Maintains a rolling window of call outcomes. The circuit trips to OPEN if:
    1. The `window_size` history has at least `min_throughput` events.
    2. The error rate (errors / total) > `target_error_rate`.

    Once OPEN, it waits `recovery_timeout` seconds before transitioning
    to HALF_OPEN. In HALF_OPEN, if a request succeeds, it CLOSES and
    clears the window. If it fails, it returns to OPEN.

    Args:
        name: Identifier for logging.
        window_size: Number of recent calls to track.
        min_throughput: Minimum requests before considering error rate.
        target_error_rate: Desired error rate boundary (0.0 - 1.0).
        recovery_timeout: Seconds before attempting half-open recovery.

    """

    def __init__(
        self,
        name: str = "default",
        *,
        window_size: int = 100,
        min_throughput: int = 10,
        target_error_rate: float = 0.5,
        recovery_timeout: float = 30.0,
    ) -> None:
        """Initialize the adaptive circuit breaker."""
        self.name = name
        self._min_throughput = self._validate_min_throughput(min_throughput)
        validated_window = self._validate_window_size(window_size, self._min_throughput)
        self._target_error_rate = self._validate_target_error_rate(target_error_rate)
        self._recovery_timeout = self._validate_recovery_timeout(recovery_timeout)

        # Rolling window: True = success, False = failure
        self._window: deque[bool] = deque(maxlen=validated_window)
        self._state = CircuitState.CLOSED
        self._last_opened_at: float = 0.0
        self._lock = threading.Lock()

    @staticmethod
    def _validate_min_throughput(min_throughput: int) -> int:
        if isinstance(min_throughput, bool) or not isinstance(min_throughput, int):
            raise TypeError("min_throughput must be an integer")
        if min_throughput < 1:
            raise ValueError("min_throughput must be at least 1")
        return min_throughput

    @staticmethod
    def _validate_window_size(window_size: int, min_throughput: int) -> int:
        if isinstance(window_size, bool) or not isinstance(window_size, int):
            raise TypeError("window_size must be an integer")
        if window_size < 1 or window_size < min_throughput:
            raise ValueError("window_size must be at least 1 and >= min_throughput")
        return window_size

    @staticmethod
    def _to_finite_float(value: float, msg: str) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(msg)
        try:
            result = float(value)
        except OverflowError as exc:
            raise ValueError(msg) from exc
        if not math.isfinite(result):
            raise ValueError(msg)
        return result

    @classmethod
    def _validate_target_error_rate(cls, target_error_rate: float) -> float:
        msg = "target_error_rate must be a finite number between 0.0 and 1.0"
        rate = cls._to_finite_float(target_error_rate, msg)
        if rate < 0.0 or rate > 1.0:
            raise ValueError(msg)
        return rate

    @classmethod
    def _validate_recovery_timeout(cls, recovery_timeout: float) -> float:
        msg = "recovery_timeout must be a finite non-negative number"
        timeout_f = cls._to_finite_float(recovery_timeout, msg)
        if timeout_f < 0:
            raise ValueError(msg)
        return timeout_f

    def _calculate_elapsed_time(self, now: float) -> float:
        """Calculate elapsed time since the circuit opened."""
        last_opened = self._last_opened_at
        if not isinstance(last_opened, (int, float)) or not math.isfinite(last_opened):
            return self._recovery_timeout

        elapsed = now - last_opened
        return self._recovery_timeout if elapsed < 0 else elapsed

    def _check_half_open_transition(self) -> None:
        """Evaluate if an OPEN circuit should transition to HALF_OPEN."""
        now = time.monotonic()
        elapsed = self._calculate_elapsed_time(now)

        if math.isfinite(now) and elapsed >= self._recovery_timeout:
            self._state = CircuitState.HALF_OPEN
            logger.info("Adaptive breaker '%s' entering HALF_OPEN state", self.name)

    @property
    def state(self) -> CircuitState:
        """Current circuit state. May evaluate timeouts and switch to HALF_OPEN."""
        with self._lock:
            if self._state is CircuitState.OPEN:
                self._check_half_open_transition()
            return self._state

    def _calculate_error_rate(self, total: int) -> float:
        """Calculate the current error rate in the window."""
        if total <= 0:
            return 0.0
        errors = sum(1 for ok in self._window if not ok)
        return errors / total

    def _get_safe_target_rate(self) -> float:
        """Safely retrieve the target error rate."""
        target_rate = self._target_error_rate
        if not isinstance(target_rate, (int, float)) or not math.isfinite(target_rate):
            return -1.0  # Fail closed
        return float(target_rate)

    def _transition_to_open(self, error_rate: float, target_rate: float) -> None:
        """Transition the circuit to the OPEN state."""
        self._state = CircuitState.OPEN
        self._last_opened_at = time.monotonic()

        log_target = target_rate if target_rate >= 0 else 0.0
        logger.warning(
            "Adaptive breaker '%s' OPENED. Error rate %.2f > %.2f",
            self.name,
            error_rate,
            log_target,
        )

    def _get_safe_min_throughput(self) -> int:
        """Safely retrieve the minimum throughput."""
        min_throughput = self._min_throughput
        if not isinstance(min_throughput, (int, float)) or not math.isfinite(
            min_throughput
        ):
            return 1
        return int(min_throughput)

    def _evaluate_trip(self) -> None:
        """Evaluate if the circuit should trip open.

        MUST BE CALLED UNDER LOCK.
        """
        if self._state is not CircuitState.CLOSED:
            return

        total = len(self._window)
        min_throughput = self._get_safe_min_throughput()

        if total < min_throughput:
            return

        error_rate = self._calculate_error_rate(total)
        target_rate = self._get_safe_target_rate()

        if error_rate > target_rate:
            self._transition_to_open(error_rate, target_rate)

    def record_success(self) -> None:
        """Record a successful call."""
        with self._lock:
            if self._state is CircuitState.HALF_OPEN:
                # Full recovery on success
                self._state = CircuitState.CLOSED
                self._window.clear()
                logger.info(
                    "Adaptive breaker '%s' CLOSED after successful half-open recovery.",
                    self.name,
                )

            self._window.append(True)
            self._evaluate_trip()

    def record_failure(self, _exc: Exception) -> None:
        """Record a failed call.

        Args:
            _exc: The exception that occurred.

        """
        with self._lock:
            if self._state is CircuitState.HALF_OPEN:
                # Return to open immediately on failure
                self._state = CircuitState.OPEN
                self._last_opened_at = time.monotonic()
                logger.warning(
                    "Adaptive breaker '%s' RETURNED to OPEN after half-open failure.",
                    self.name,
                )

            self._window.append(False)
            self._evaluate_trip()

    def should_allow(self) -> bool:
        """Check if a call should be attempted.

        Returns:
            ``True`` if the circuit permits a call.

        """
        return self.state in (CircuitState.CLOSED, CircuitState.HALF_OPEN)

    def reset(self) -> None:
        """Reset the breaker and window."""
        with self._lock:
            self._window.clear()
            self._state = CircuitState.CLOSED
            self._last_opened_at = 0.0

    @property
    def metrics(self) -> AdaptiveMetrics:
        """Snapshot of current adaptive metrics."""
        with self._lock:
            return _build_adaptive_metrics(self._window, self._state)
