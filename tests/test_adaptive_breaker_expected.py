"""Tests for AdaptiveCircuitBreaker."""

from unittest.mock import patch

import pytest

from taipanstack.resilience.adaptive.adaptive_breaker import (
    AdaptiveCircuitBreaker,
    AdaptiveMetrics,
)
from taipanstack.resilience.circuit_breaker import CircuitState


class TestAdaptiveCircuitBreaker:
    """Tests for the adaptive circuit breaker."""

    def test_adaptive_breaker_initial_state_closed(self) -> None:
        """Starts in CLOSED state."""
        ab = AdaptiveCircuitBreaker("test")
        assert ab.state.value == CircuitState.CLOSED.value
        assert ab.should_allow()

    def test_adaptive_breaker_record_success(self) -> None:
        """Success updates window and keeps state closed."""
        ab = AdaptiveCircuitBreaker("test")
        ab.record_success()
        m = ab.metrics
        assert m.total_calls == 1
        assert m.success_rate == 1.0
        assert m.state.value == CircuitState.CLOSED.value

    def test_adaptive_breaker_record_failure_below_throughput(
        self,
    ) -> None:
        """Failures update window, but don't trip if below min throughput."""
        ab = AdaptiveCircuitBreaker("test", min_throughput=5, target_error_rate=0.1)
        # 4 failures, 0 successes (100% error rate). Below 5 throughput.
        for _ in range(4):
            ab.record_failure(RuntimeError("fail"))

        m = ab.metrics
        assert m.total_calls == 4
        assert m.error_count == 4
        assert m.state.value == CircuitState.CLOSED.value

    def test_adaptive_breaker_trips_open_on_enough_failures(
        self,
    ) -> None:
        """Breaker opens after enough cumulative failures (burst)."""
        ab = AdaptiveCircuitBreaker("test", min_throughput=5, target_error_rate=0.5)

        # We need more than 50% failures out of at least 5. Let's do 6 failures out of 6.
        for _ in range(6):
            ab.record_failure(RuntimeError("fail"))

        assert ab.state.value == CircuitState.OPEN.value
        assert not ab.should_allow()

    def test_adaptive_breaker_stays_closed_if_under_target_rate(
        self,
    ) -> None:
        """If error rate is below target, it stays closed even at high throughput."""
        ab = AdaptiveCircuitBreaker("test", min_throughput=5, target_error_rate=0.5)

        # Do 10 requests: 6 successes, 4 failures (40% error rate).
        # We must do successes first so it doesn't trip on the 5th request (which would be 100% failure rate).
        for _ in range(6):
            ab.record_success()
        for _ in range(4):
            ab.record_failure(RuntimeError("fail"))

        assert ab.state.value == CircuitState.CLOSED.value
        assert ab.should_allow()

    def test_adaptive_breaker_half_open_recovery(self) -> None:
        """Breaker transitions to HALF_OPEN after timeout, then CLOSED on success."""
        with patch(
            "taipanstack.resilience.adaptive.adaptive_breaker.time.monotonic"
        ) as mock_time:
            # Time 0
            mock_time.return_value = 0.0
            ab = AdaptiveCircuitBreaker(
                "test", min_throughput=2, target_error_rate=0.5, recovery_timeout=10.0
            )

            # Trip it open
            ab.record_failure(RuntimeError("fail"))
            ab.record_failure(RuntimeError("fail"))
            assert ab.state.value == CircuitState.OPEN.value

            # Time 11: Past timeout, should go to half-open
            mock_time.return_value = 11.0
            assert ab.state.value == CircuitState.HALF_OPEN.value
            assert ab.should_allow()

            # Successful call should close it
            ab.record_success()
            assert ab.state.value == CircuitState.CLOSED.value
            assert ab.metrics.total_calls == 1  # Just the success

    def test_adaptive_breaker_half_open_failure_returns_to_open(
        self,
    ) -> None:
        """Breaker transitions to HALF_OPEN after timeout, then back OPEN on failure."""
        with patch(
            "taipanstack.resilience.adaptive.adaptive_breaker.time.monotonic"
        ) as mock_time:
            # Time 0
            mock_time.return_value = 0.0
            ab = AdaptiveCircuitBreaker(
                "test", min_throughput=2, target_error_rate=0.5, recovery_timeout=10.0
            )

            ab.record_failure(RuntimeError("fail"))
            ab.record_failure(RuntimeError("fail"))

            # Time 11: Past timeout, should go to half-open
            mock_time.return_value = 11.0
            assert ab.state.value == CircuitState.HALF_OPEN.value

            # Failure puts it back to open
            ab.record_failure(RuntimeError("fail"))
            assert ab.state.value == CircuitState.OPEN.value
            assert ab._last_opened_at == 11.0  # Last opened updated

            # At time 15 it's still open
            mock_time.return_value = 15.0
            assert ab.state.value == CircuitState.OPEN.value

    def test_adaptive_breaker_reset_clears_window(self) -> None:
        """Reset clears window and closes breaker."""
        ab = AdaptiveCircuitBreaker("test", min_throughput=2, target_error_rate=0.1)
        ab.record_failure(RuntimeError("fail"))
        ab.record_failure(RuntimeError("fail"))

        assert ab.state.value == CircuitState.OPEN.value
        ab.reset()
        assert ab.state.value == CircuitState.CLOSED.value
        assert ab.metrics.total_calls == 0

    def test_adaptive_breaker_metrics_snapshot(self) -> None:
        """Metrics returns correct snapshot."""
        ab = AdaptiveCircuitBreaker("test", min_throughput=10, target_error_rate=0.9)
        ab.record_success()
        ab.record_success()
        ab.record_failure(RuntimeError("x"))

        m = ab.metrics
        assert isinstance(m, AdaptiveMetrics)
        assert m.total_calls == 3
        assert m.error_count == 1
        assert abs(m.error_rate - 1 / 3) < 1e-9
        assert abs(m.success_rate - 2 / 3) < 1e-9

    def test_adaptive_breaker_empty_metrics(self) -> None:
        """Empty metrics return safe defaults."""
        ab = AdaptiveCircuitBreaker("test")
        m = ab.metrics
        assert m.total_calls == 0
        assert m.error_count == 0
        assert m.error_rate == 0.0
        assert m.success_rate == 1.0

    def test_adaptive_breaker_burst_scenario(self) -> None:
        """Testing a burst scenario where error rates shift over a sliding window."""
        # Window size 10, min throughput 5, trip at 50% failures
        ab = AdaptiveCircuitBreaker(
            "test", window_size=10, min_throughput=5, target_error_rate=0.5
        )

        # 10 successes
        for _ in range(10):
            ab.record_success()

        assert ab.state.value == CircuitState.CLOSED.value

        # 6 failures push the oldest 6 successes out
        for _ in range(6):
            ab.record_failure(RuntimeError("burst"))

        # The window is now: [True, True, True, True, False, False, False, False, False, False]
        # Total: 10, Errors: 6 -> Error rate 60% -> Tripped!
        assert ab.state.value == CircuitState.OPEN.value


@pytest.mark.parametrize(
    ("window_size", "min_throughput"),
    [(0, 1), (-5, 1), (5, 10)],
)
def test_adaptive_breaker_invalid_window_size_raises(
    window_size: int, min_throughput: int
) -> None:
    """window_size < 1 or < min_throughput must raise ValueError."""
    with pytest.raises(ValueError, match="window_size"):
        AdaptiveCircuitBreaker(window_size=window_size, min_throughput=min_throughput)


@pytest.mark.parametrize("bad_window", [True, False, 10.5])
def test_adaptive_breaker_non_int_window_size_raises(bad_window: object) -> None:
    """Non-int or bool window_size must raise TypeError."""
    with pytest.raises(TypeError, match="window_size"):
        AdaptiveCircuitBreaker(window_size=bad_window, min_throughput=1)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_min", [True, False, 1.5, float("nan"), "5"])
def test_adaptive_breaker_invalid_min_throughput_type(bad_min: object) -> None:
    """min_throughput must reject bool, float, NaN, and non-int types."""
    with pytest.raises(TypeError, match="min_throughput must be an integer"):
        AdaptiveCircuitBreaker(min_throughput=bad_min)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_rate", [True, False, "0.5"])
def test_adaptive_breaker_invalid_target_error_rate_type(bad_rate: object) -> None:
    """target_error_rate must reject bool and non-numeric types."""
    with pytest.raises(TypeError, match="target_error_rate must be a finite number"):
        AdaptiveCircuitBreaker(target_error_rate=bad_rate)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad_rate",
    [float("nan"), float("inf"), float("-inf"), -0.1, 1.1, 10**400],
)
def test_adaptive_breaker_invalid_target_error_rate_value(
    bad_rate: int | float,
) -> None:
    """target_error_rate must reject non-finite, out-of-range, and overflowing ints."""
    with pytest.raises(ValueError, match="target_error_rate must be a finite number"):
        AdaptiveCircuitBreaker(target_error_rate=bad_rate)


def test_adaptive_breaker_recovery_timeout_rejects_bool_and_overflow() -> None:
    """recovery_timeout must reject bool with TypeError and huge int with ValueError."""
    with pytest.raises(TypeError, match="recovery_timeout must be"):
        AdaptiveCircuitBreaker(recovery_timeout=True)
    with pytest.raises(TypeError, match="recovery_timeout must be"):
        AdaptiveCircuitBreaker(recovery_timeout=False)
    with pytest.raises(ValueError, match="recovery_timeout must be"):
        AdaptiveCircuitBreaker(recovery_timeout=10**400)
