"""Tests for security decorators."""

import sys
import time
import warnings

import pytest

from taipanstack.security.decorators import (
    OperationTimeoutError,
    ValidationError,
    deprecated,
    guard_exceptions,
    require_type,
    timeout,
    validate_inputs,
)
from taipanstack.security.guards import SecurityError


class TestValidateInputs:
    """Tests for @validate_inputs decorator."""

    def test_security_decorators_valid_inputs_pass(self) -> None:
        """Test that valid inputs pass through."""

        def positive_int(x: int) -> int:
            if x <= 0:
                raise ValueError("Must be positive")
            return x

        @validate_inputs(n=positive_int)
        def double(n: int) -> int:
            return n * 2

        assert double(5) == 10

    def test_security_decorators_invalid_input_raises_validation_error(
        self,
    ) -> None:
        """Test that invalid input raises ValidationError."""

        def positive_int(x: int) -> int:
            if x <= 0:
                raise ValueError("Must be positive")
            return x

        @validate_inputs(n=positive_int)
        def double(n: int) -> int:
            return n * 2

        with pytest.raises(ValidationError, match="Must be positive"):
            double(-5)

    def test_security_decorators_validation_error_has_param_name(
        self,
    ) -> None:
        """Test that ValidationError includes parameter name."""

        def always_fail(x: str) -> None:
            raise ValueError("Always fails")

        @validate_inputs(name=always_fail)
        def greet(name: str) -> str:
            return f"Hello {name}"

        with pytest.raises(ValidationError) as exc_info:
            greet("test")
        assert exc_info.value.param_name == "name"

    def test_security_decorators_multiple_validators(self) -> None:
        """Test multiple validators on different params."""

        def min_length(s: str) -> str:
            if len(s) < 3:
                raise ValueError("Too short")
            return s

        def max_value(n: int) -> int:
            if n > 100:
                raise ValueError("Too large")
            return n

        @validate_inputs(name=min_length, age=max_value)
        def register(name: str, age: int) -> dict:
            return {"name": name, "age": age}

        # Valid
        result = register("Alice", 30)
        assert result["name"] == "Alice"

        # Invalid name
        with pytest.raises(ValidationError, match="Too short"):
            register("Al", 30)

        # Invalid age
        with pytest.raises(ValidationError, match="Too large"):
            register("Alice", 150)


class TestGuardExceptions:
    """Tests for @guard_exceptions decorator."""

    def test_security_decorators_no_exception_passes_through(
        self,
    ) -> None:
        """Test that successful execution passes through."""

        @guard_exceptions(catch=(ValueError,))
        def safe_func() -> str:
            return "success"

        assert safe_func() == "success"

    def test_security_decorators_caught_exception_returns_default(
        self,
    ) -> None:
        """Test that caught exception returns default."""

        @guard_exceptions(catch=(ValueError,), default="fallback")
        def failing_func() -> str:
            raise ValueError("error")

        assert failing_func() == "fallback"

    def test_security_decorators_uncaught_exception_propagates(
        self,
    ) -> None:
        """Test that uncaught exceptions propagate."""

        @guard_exceptions(catch=(ValueError,))
        def failing_func() -> str:
            raise TypeError("wrong type")

        with pytest.raises(TypeError):
            failing_func()

    def test_security_decorators_reraise_as_security_error(
        self,
    ) -> None:
        """Test reraising as SecurityError."""

        @guard_exceptions(catch=(IOError,), reraise_as=SecurityError)
        def read_file() -> str:
            raise OSError("file not found")

        with pytest.raises(SecurityError):
            read_file()

    def test_security_decorators_reraise_as_custom_exception(
        self,
    ) -> None:
        """Test reraising as custom exception type."""

        class CustomError(Exception):
            """Expected error block."""

            def __str__(self):
                return "expected"

        @guard_exceptions(catch=(ValueError,), reraise_as=CustomError)
        def failing_func() -> str:
            raise ValueError("original")

        with pytest.raises(CustomError):
            failing_func()


class TestTimeout:
    """Tests for @timeout decorator."""

    def test_security_decorators_fast_function_succeeds(self) -> None:
        """Test that fast functions succeed."""

        @timeout(5.0)
        def fast_func() -> str:
            return "done"

        assert fast_func() == "done"

    def test_security_decorators_slow_function_times_out(
        self,
    ) -> None:
        """Test that slow functions time out."""

        @timeout(0.1, use_signal=False)
        def slow_func() -> str:
            time.sleep(1)
            return "done"

        with pytest.raises(OperationTimeoutError):
            slow_func()

    def test_security_decorators_timeout_error_has_details(
        self,
    ) -> None:
        """Test OperationTimeoutError has seconds and func_name."""

        @timeout(0.1, use_signal=False)
        def named_func() -> None:
            time.sleep(1)

        with pytest.raises(OperationTimeoutError) as exc_info:
            named_func()
        assert exc_info.value.seconds == 0.1
        assert exc_info.value.func_name == "named_func"

    def test_security_decorators_timeout_negative_value(self) -> None:
        """Test timeout with negative seconds."""
        with pytest.raises(
            ValueError, match="timeout must be a finite positive number"
        ):

            @timeout(-1.0)
            def func() -> None:
                return None

    def test_security_decorators_timeout_nan_value(self) -> None:
        """Test timeout with NaN seconds."""
        with pytest.raises(
            ValueError, match="timeout must be a finite positive number"
        ):

            @timeout(float("nan"))
            def func() -> None:
                return None

    def test_security_decorators_timeout_inf_value(self) -> None:
        """Test timeout with Infinity seconds."""
        with pytest.raises(
            ValueError, match="timeout must be a finite positive number"
        ):

            @timeout(float("inf"))
            def func() -> None:
                return None

    @pytest.mark.parametrize("bad_seconds", [0, 0.0, False, True])
    def test_security_decorators_timeout_zero_and_bool_rejected(
        self, bad_seconds: object
    ) -> None:
        """Test timeout rejects zero and boolean values."""
        with pytest.raises(
            ValueError, match="timeout must be a finite positive number"
        ):

            @timeout(bad_seconds)  # type: ignore[arg-type]
            def func() -> None:
                return None

    @pytest.mark.skipif(
        sys.platform == "win32", reason="SIGALRM not supported on Windows"
    )
    def test_security_decorators_nested_signal_timeout_restores_outer(self) -> None:
        """Inner signal timeout must restore outer timer on exit."""

        @timeout(0.05, use_signal=True)
        def inner_fast() -> str:
            return "ok"

        @timeout(0.08, use_signal=True)
        def outer_slow() -> str:
            assert inner_fast() == "ok"
            time.sleep(0.5)
            return "never"

        with pytest.raises(OperationTimeoutError) as exc_info:
            outer_slow()
        assert exc_info.value.func_name == "outer_slow"

    @pytest.mark.skipif(
        sys.platform == "win32", reason="SIGALRM not supported on Windows"
    )
    def test_security_decorators_nested_signal_timeout_clamps_to_outer(self) -> None:
        """Inner timeout longer than outer remaining time must not extend outer deadline."""

        @timeout(5.0, use_signal=True)
        def inner_long() -> str:
            time.sleep(0.5)
            return "never"

        @timeout(0.06, use_signal=True)
        def outer_short() -> str:
            return inner_long()

        with pytest.raises(OperationTimeoutError) as exc_info:
            outer_short()
        assert exc_info.value.func_name == "outer_short"

    def test_security_decorators_timeout_with_exception_in_thread(
        self,
    ) -> None:
        @timeout(1.0, use_signal=False)
        def func_raises() -> None:
            raise ValueError("Thread error")

        with pytest.raises(ValueError, match="Thread error"):
            func_raises()

    def test_security_decorators_timeout_with_success_in_thread(
        self,
    ) -> None:
        @timeout(1.0, use_signal=False)
        def func_success() -> str:
            return "success"

        assert func_success() == "success"


class TestDeprecated:
    """Tests for @deprecated decorator."""

    def test_security_decorators_emits_deprecation_warning(
        self,
    ) -> None:
        """Test that deprecated function emits warning."""

        @deprecated("Use new_func instead")
        def old_func() -> str:
            return "old"

        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            result = old_func()

        assert result == "old"
        assert len(w) == 1
        assert issubclass(w[0].category, DeprecationWarning)
        assert "old_func is deprecated" in str(w[0].message)

    def test_security_decorators_includes_removal_version(
        self,
    ) -> None:
        """Test that removal version is included in warning."""

        @deprecated(removal_version="2.0")
        def old_func() -> None:
            return None

        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            old_func()

        assert "version 2.0" in str(w[0].message)


class TestRequireType:
    """Tests for @require_type decorator."""

    def test_security_decorators_correct_types_pass(self) -> None:
        """Test that correct types pass through."""

        @require_type(name=str, count=int)
        def greet(name: str, count: int) -> str:
            return f"Hello {name}" * count

        assert greet("World", 2) == "Hello WorldHello World"

    def test_security_decorators_wrong_type_raises_type_error(
        self,
    ) -> None:
        """Test that wrong type raises TypeError."""

        @require_type(name=str)
        def greet(name: str) -> str:
            return f"Hello {name}"

        with pytest.raises(TypeError, match="expected str, got int"):
            greet(123)

    def test_security_decorators_multiple_type_checks(self) -> None:
        """Test checking multiple parameters."""

        @require_type(a=int, b=int)
        def add(a: int, b: int) -> int:
            return a + b

        assert add(1, 2) == 3

        with pytest.raises(TypeError):
            add("1", 2)


class TestWindowsSignalCoverage:
    def test_security_decorators_windows_signal_coverage(
        self,
    ) -> None:
        """Mock Unix signal behavior to get coverage on Windows for _timeout_with_signal."""
        from unittest.mock import MagicMock, patch

        import pytest

        from taipanstack.security import decorators

        mock_signal = MagicMock()
        mock_signal.SIGALRM = 14
        mock_signal.ITIMER_REAL = 0

        def mock_setitimer(which, seconds, interval=0.0):
            return None

        mock_signal.setitimer = mock_setitimer
        mock_signal.getitimer.return_value = (0.0, 0.0)

        with patch.object(decorators, "signal", mock_signal, create=True):
            result = decorators._timeout_with_signal(lambda: "success", 1.0, (), {})
            assert result == "success"

        def failing_func():
            handler = mock_signal.signal.call_args[0][1]
            handler(14, None)

        with patch.object(decorators, "signal", mock_signal, create=True):
            with pytest.raises(decorators.OperationTimeoutError):
                decorators._timeout_with_signal(failing_func, 1.0, (), {})

        # To hit `if can_use_signal` we mock sys.platform to linux
        with patch("sys.platform", "linux"):
            with patch.object(decorators, "signal", mock_signal, create=True):

                @decorators.timeout(1.0, use_signal=True)
                def dummy():
                    return "ok"

                assert dummy() == "ok"

        with patch.object(decorators, "signal", mock_signal, create=True):
            mock_signal.getitimer.return_value = (0.5, 0.0)
            assert (
                decorators._timeout_with_signal(lambda: "clamped", 1.0, (), {})
                == "clamped"
            )
            assert (
                decorators._timeout_with_signal(lambda: "restored", 0.2, (), {})
                == "restored"
            )


def test_security_decorators_timeout_thread_uses_bounded_daemon_thread() -> None:
    import threading

    from taipanstack.security import decorators as dec_mod

    thread_info: list[tuple[str, bool]] = []

    @dec_mod.timeout(1.0, use_signal=False)
    def record_thread() -> str:
        cur = threading.current_thread()
        thread_info.append((cur.name, cur.daemon))
        return "ok"

    assert record_thread() == "ok"
    assert not hasattr(dec_mod, "_get_timeout_executor")
    assert thread_info[-1][0].startswith("taipan-timeout")
    assert thread_info[-1][1] is True


def test_timeout_thread_mode_allows_fn_and_seconds_kwargs() -> None:
    """Decorated functions with 'fn' or 'seconds' kwargs must not collide."""
    import taipanstack.security.decorators as dec_mod

    @dec_mod.timeout(1.0, use_signal=False)
    def wait_job(fn: str = "noop", seconds: int = 0) -> tuple[str, int]:
        return (fn, seconds)

    assert wait_job(fn="sync", seconds=5) == ("sync", 5)


def test_security_decorators_require_type_rejects_bool_for_int() -> None:
    """@require_type(count=int) must reject bool values while flag=bool accepts them."""

    @require_type(count=int)
    def take_int(count: int) -> int:
        return count

    @require_type(flag=bool)
    def take_bool(flag: bool) -> bool:
        return flag

    with pytest.raises(TypeError, match="expected int, got bool"):
        take_int(True)
    with pytest.raises(TypeError, match="expected int, got bool"):
        take_int(False)

    assert take_bool(True) is True
    assert take_bool(False) is False


def test_security_decorators_timeout_rejects_overflow_int() -> None:
    """timeout() must convert OverflowError from huge ints into ValueError."""
    with pytest.raises(ValueError, match="timeout must be a finite positive number"):
        timeout(10**400)


def test_security_decorators_timeout_with_signal_none_old_handler_still_disarms() -> (
    None
):
    """When signal.signal returns None (C handler), timer is still disarmed safely."""
    from unittest.mock import MagicMock, patch

    from taipanstack.security import decorators

    mock_signal = MagicMock()
    mock_signal.SIGALRM = 14
    mock_signal.ITIMER_REAL = 0
    mock_signal.getitimer.return_value = (0.0, 0.0)
    mock_signal.signal.return_value = None

    with patch.object(decorators, "signal", mock_signal):
        assert decorators._timeout_with_signal(lambda: "ok", 1.0, (), {}) == "ok"

    mock_signal.setitimer.assert_any_call(mock_signal.ITIMER_REAL, 0)
    assert mock_signal.signal.call_count == 1
