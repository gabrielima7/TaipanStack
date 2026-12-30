"""Tests for rate limiting utils."""

import math
import time

import pytest

from taipanstack.utils.rate_limit import RateLimiter, RateLimitError, rate_limit


class TestRateLimiter:
    """Tests for the RateLimiter token bucket."""

    def test_utils_rate_limit_non_finite_initialization(self) -> None:
        """Non-finite max_calls or time_window raises ValueError."""
        with pytest.raises(ValueError, match="finite numbers"):
            RateLimiter(10, float("inf"))
        with pytest.raises(ValueError, match="finite numbers"):
            RateLimiter(float("inf"), 1.0)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="finite numbers"):
            RateLimiter(float("nan"), 1.0)  # type: ignore[arg-type]

    def test_utils_rate_limit_invalid_initialization(self) -> None:
        """Non-positive args raise ValueError."""
        with pytest.raises(ValueError, match="must be > 0"):
            RateLimiter(0, 1.0)
        with pytest.raises(ValueError, match="must be > 0"):
            RateLimiter(10, -1.0)

    def test_utils_rate_limit_consume_edge_tokens(self) -> None:
        """Non-finite token requests fail; zero/negative requests pass."""
        limiter = RateLimiter(10, 1.0)
        assert limiter.consume(float("nan")) is False
        assert limiter.consume(float("inf")) is False
        assert limiter.consume(0.0) is True
        assert limiter.consume(-1.0) is True

    def test_utils_rate_limit_consume_success(self) -> None:
        """Consume tokens up to capacity then reject."""
        limiter = RateLimiter(max_calls=2, time_window=1.0)
        assert limiter.consume() is True
        assert limiter.consume() is True
        assert limiter.consume() is False

    def test_utils_rate_limit_consume_refill(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Tokens refill proportionally to elapsed time and cap at capacity."""
        mock_time = 100.0
        monkeypatch.setattr(time, "monotonic", lambda: mock_time)

        limiter = RateLimiter(max_calls=1, time_window=1.0)
        assert limiter.consume() is True
        assert limiter.consume() is False

        mock_time = 101.0
        assert limiter.consume() is True
        assert limiter.consume() is False

        mock_time = 200.0
        assert limiter.consume() is True
        assert limiter.consume() is False

    def test_utils_rate_limit_rejects_bool_and_overflow_initialization(self) -> None:
        """Bool and huge int args raise ValueError."""
        for bad in (True, False, 10**400):
            with pytest.raises(ValueError, match="finite numbers"):
                RateLimiter(bad, 1.0)
            with pytest.raises(ValueError, match="finite numbers"):
                RateLimiter(10, bad)

    def test_utils_rate_limit_consume_rejects_bool_non_numeric_and_overflow(
        self,
    ) -> None:
        """Invalid token types and huge ints return False without mutating tokens."""
        limiter = RateLimiter(max_calls=5, time_window=10.0)
        assert limiter.consume(True) is False
        assert limiter.consume(False) is False
        assert limiter.consume("1") is False  # type: ignore[arg-type]
        assert limiter.consume(10**400) is False
        assert limiter.tokens == 5.0

    def test_utils_rate_limit_extreme_floats_no_nan_and_capped(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Extreme floats avoid 0.0 * inf NaN and cap refill at capacity."""
        mock_time = 100.0
        monkeypatch.setattr(time, "monotonic", lambda: mock_time)
        limiter = RateLimiter(max_calls=1e308, time_window=1e-300)  # type: ignore[arg-type]
        assert limiter.consume(1.0) is True
        assert math.isfinite(limiter.tokens)

        mock_time = 101.0
        assert limiter.consume(1.0) is True
        assert math.isfinite(limiter.tokens)
        assert limiter.tokens == limiter.capacity


class TestRateLimitDecorator:
    """Tests for the @rate_limit decorator."""

    def test_utils_rate_limit_eager_validation(self) -> None:
        """rate_limit validates arguments eagerly before decoration."""
        for bad in (True, False, 0, -1, 10**400):
            with pytest.raises(ValueError):
                rate_limit(bad, 1.0)
            with pytest.raises(ValueError):
                rate_limit(1, bad)

    def test_utils_rate_limit_sync_rate_limit(self) -> None:
        """Rate limit applied to sync function."""

        @rate_limit(max_calls=2, time_window=10.0)
        def process() -> int:
            return 42

        assert process().ok_value == 42
        assert process().ok_value == 42
        res3 = process()
        assert res3.is_err()
        assert isinstance(res3.err_value, RateLimitError)

    @pytest.mark.asyncio
    async def test_utils_rate_limit_async_rate_limit(self) -> None:
        """Rate limit applied to async function."""

        @rate_limit(max_calls=1, time_window=10.0)
        async def fetch_data() -> str:
            return "async data"

        assert (await fetch_data()).ok_value == "async data"
        res2 = await fetch_data()
        assert res2.is_err()
        assert isinstance(res2.err_value, RateLimitError)
