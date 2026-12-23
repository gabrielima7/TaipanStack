"""
Adaptive Retry — learns optimal backoff from runtime outcomes.

Tracks recent retry outcomes in a rolling window and computes
the best delay for each attempt level, favouring delays that
historically led to successful retries.
"""

from __future__ import annotations

import math
import statistics
import threading
from collections import defaultdict, deque
from dataclasses import dataclass

from taipanstack.resilience.retry import RetryConfig


def _validate_non_negative_delay(name: str, value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a finite non-negative number")
    try:
        num = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} must be a finite non-negative number") from exc
    if not math.isfinite(num) or num < 0:
        raise ValueError(f"{name} must be a finite non-negative number")
    return num


def _validate_positive_int(name: str, value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be a positive integer")
    if value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


@dataclass(frozen=True)
class RetryMetrics:
    """Snapshot of adaptive retry metrics.

    Attributes:
        success_rate: Overall success rate (0.0 - 1.0).
        avg_delay: Average delay across all successful retries.
        p95_delay: 95th percentile delay.
        total_outcomes: Total tracked outcomes.

    """

    success_rate: float
    avg_delay: float
    p95_delay: float
    total_outcomes: int


@dataclass(frozen=True)
class _Outcome:
    """Record of a single retry outcome."""

    attempt: int
    success: bool
    elapsed: float


class AdaptiveRetry:
    """Retry strategy that learns optimal delays from outcomes.

    Maintains per-attempt-level statistics and returns the delay
    that historically led to successful retries at that attempt
    level.

    Args:
        min_delay: Minimum delay in seconds.
        max_delay: Maximum delay in seconds.
        window_size: Number of recent outcomes to track.
        max_attempts: Default max attempts for ``to_retry_config()``.

    Example:
        >>> ar = AdaptiveRetry(min_delay=0.1, max_delay=30.0)
        >>> ar.record_outcome(attempt=1, success=True, elapsed=0.5)
        >>> delay = ar.get_delay(attempt=1)

    """

    def __init__(
        self,
        *,
        min_delay: float = 0.1,
        max_delay: float = 60.0,
        window_size: int = 50,
        max_attempts: int = 3,
    ) -> None:
        """Initialize the adaptive retry.

        Args:
            min_delay: Minimum delay.
            max_delay: Maximum delay.
            window_size: Rolling window size.
            max_attempts: Default max attempts.

        """
        self._min_delay = _validate_non_negative_delay("min_delay", min_delay)
        self._max_delay = _validate_non_negative_delay("max_delay", max_delay)
        if self._min_delay > self._max_delay:
            raise ValueError("min_delay must be <= max_delay")
        window_size = _validate_positive_int("window_size", window_size)
        self._max_attempts = _validate_positive_int("max_attempts", max_attempts)
        self._lock = threading.Lock()

        # Per-attempt deque of outcomes
        self._outcomes: deque[_Outcome] = deque(maxlen=window_size)
        # Per-attempt successful delays
        self._success_delays: dict[int, deque[float]] = defaultdict(
            lambda: deque(maxlen=window_size),
        )

    def record_outcome(
        self,
        attempt: int,
        success: bool,
        elapsed: float,
    ) -> None:
        """Record a retry outcome.

        Args:
            attempt: Attempt number (1-indexed).
            success: Whether the attempt succeeded.
            elapsed: Time elapsed before this attempt was made.

        """
        elapsed = _validate_non_negative_delay("elapsed", elapsed)
        outcome = _Outcome(attempt=attempt, success=success, elapsed=elapsed)
        with self._lock:
            self._outcomes.append(outcome)
            if success:
                self._success_delays[attempt].append(elapsed)

    def _get_historical_delays(self, attempt: int) -> list[float]:
        """Safely fetch historical delays for a given attempt."""
        with self._lock:
            return list(self._success_delays.get(attempt, []))

    def _calculate_fallback_delay(self, attempt: int) -> float:
        """Calculate exponential backoff fallback delay."""
        try:
            fallback_delay = self._min_delay * (2.0 ** (attempt - 1))
        except OverflowError:
            fallback_delay = self._max_delay
        return max(self._min_delay, min(fallback_delay, self._max_delay))

    def get_delay(self, attempt: int) -> float:
        """Get the learned optimal delay for this attempt level.

        If there is historical data for this attempt level, returns
        the median of successful delays. Otherwise uses exponential
        backoff with the configured bounds.

        Args:
            attempt: Attempt number (1-indexed).

        Returns:
            Delay in seconds.

        """
        delays = self._get_historical_delays(attempt)

        if delays:
            # Use median of successful delays as the optimal delay
            learned = statistics.median(delays)
            return max(self._min_delay, min(learned, self._max_delay))

        return self._calculate_fallback_delay(attempt)

    def to_retry_config(self) -> RetryConfig:
        """Export current state as a standard ``RetryConfig``.

        Uses the learned initial delay (attempt=1) if available.

        Returns:
            A ``RetryConfig`` snapshot.

        """
        initial = self.get_delay(1)
        return RetryConfig(
            max_attempts=self._max_attempts,
            initial_delay=initial,
            max_delay=self._max_delay,
            jitter=False,
        )

    def _calculate_delay_metrics(self, all_delays: list[float]) -> tuple[float, float]:
        """Calculate average and p95 delays from a list of delays."""
        if not all_delays:
            return 0.0, 0.0

        avg_delay = statistics.mean(all_delays)
        sorted_delays = sorted(all_delays)
        idx = int(len(sorted_delays) * 0.95)
        p95_delay = sorted_delays[min(idx, len(sorted_delays) - 1)]
        return avg_delay, p95_delay

    def _compute_outcome_stats(self) -> tuple[int, int, list[float]]:
        total = len(self._outcomes)
        successes = sum(1 for o in self._outcomes if o.success)
        return total, successes, [o.elapsed for o in self._outcomes]

    def _get_outcome_stats(self) -> tuple[int, int, list[float]]:
        with self._lock:
            return self._compute_outcome_stats()

    @property
    def metrics(self) -> RetryMetrics:
        """Snapshot of current adaptive retry metrics."""
        total, successes, all_delays = self._get_outcome_stats()

        if total == 0:
            return RetryMetrics(
                success_rate=1.0,
                avg_delay=0.0,
                p95_delay=0.0,
                total_outcomes=0,
            )

        success_rate = successes / total
        avg_delay, p95_delay = self._calculate_delay_metrics(all_delays)

        return RetryMetrics(
            success_rate=success_rate,
            avg_delay=avg_delay,
            p95_delay=p95_delay,
            total_outcomes=total,
        )
