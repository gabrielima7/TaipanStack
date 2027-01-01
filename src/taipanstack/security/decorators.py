"""
Security decorators for robust Python applications.

Provides decorators for input validation, exception handling,
timeout control, and other security patterns. Compatible with
any Python framework (Flask, FastAPI, Django, etc.).
"""

import functools
import inspect
import math
import signal
import sys
import threading
import time
from collections.abc import Callable
from types import FrameType
from typing import ParamSpec, TypeVar

from taipanstack.resilience.resilience import (
    _DaemonThreadTimeoutError,
    run_with_daemon_thread_timeout,
)
from taipanstack.security.guards import SecurityError

P = ParamSpec("P")
R = TypeVar("R")
T = TypeVar("T")


def _apply_single_validator(
    param_name: str,
    value: object,
    validator: Callable[[object], object],
) -> object | None:
    try:
        return validator(value)
    except (ValueError, TypeError) as e:
        raise ValidationError(
            str(e),
            param_name=param_name,
            value=repr(value)[:100],
        ) from e


def _process_single_bound_argument(
    bound: inspect.BoundArguments,
    param_name: str,
    validator: Callable[[object], object],
) -> None:
    if param_name not in bound.arguments:  # type: ignore[misc]
        return
    value = bound.arguments[param_name]  # type: ignore[misc]
    validated = _apply_single_validator(param_name, value, validator)  # type: ignore[misc]
    if validated is not None:
        bound.arguments[param_name] = validated  # type: ignore[misc]


def _validate_bound_arguments(
    bound: inspect.BoundArguments,
    validators: dict[str, Callable[[object], object]],
) -> None:
    for param_name, validator in validators.items():
        _process_single_bound_argument(bound, param_name, validator)


def _log_guarded_exception(e: Exception, func_name: str) -> None:
    import logging

    logging.getLogger("taipanstack.security").warning(
        "Exception caught in %s: %s",
        func_name,
        str(e),
    )


def _reraise_guarded_exception(e: Exception, reraise_as: type[Exception]) -> None:
    if reraise_as == SecurityError:
        raise SecurityError(
            str(e),
            guard_name="guard_exceptions",
        ) from e
    raise reraise_as(str(e)) from e


def _handle_guarded_exception(
    e: Exception,
    func_name: str,
    reraise_as: type[Exception] | None,
    log_errors: bool,
) -> None:
    if log_errors:
        _log_guarded_exception(e, func_name)

    if reraise_as is not None:
        _reraise_guarded_exception(e, reraise_as)


def _check_bound_types(
    bound: inspect.BoundArguments,
    type_hints: dict[str, type],
) -> None:
    for param_name, expected_type in type_hints.items():
        if param_name in bound.arguments:  # type: ignore[misc]
            value = bound.arguments[param_name]  # type: ignore[misc]
            is_bool_for_int = expected_type is int and isinstance(value, bool)  # type: ignore[misc]
            if is_bool_for_int or not isinstance(value, expected_type):  # type: ignore[misc]
                raise TypeError(
                    f"Parameter '{param_name}' expected "
                    f"{expected_type.__name__}, got {type(value).__name__}",  # type: ignore[misc]
                )


class OperationTimeoutError(Exception):
    """Raised when a function exceeds its timeout limit."""

    def __init__(self, seconds: float, func_name: str = "function") -> None:
        """Initialize OperationTimeoutError.

        Args:
            seconds: The timeout that was exceeded.
            func_name: Name of the function that timed out.

        """
        self.seconds = seconds
        self.func_name = func_name
        super().__init__(f"{func_name} timed out after {seconds} seconds")


class ValidationError(Exception):
    """Raised when input validation fails."""

    def __init__(
        self,
        message: str,
        param_name: str | None = None,
        value: object = None,
    ) -> None:
        """Initialize ValidationError.

        Args:
            message: Description of the validation failure.
            param_name: Name of the parameter that failed.
            value: The invalid value (sanitized).

        """
        self.param_name = param_name
        self.value = value
        super().__init__(message)


def validate_inputs(
    **validators: Callable[[object], object],
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Decorator to validate function inputs.

    Validates function arguments using provided validator functions.
    Validators should raise ValueError or ValidationError on invalid input.

    Args:
        **validators: Mapping of parameter names to validator functions.

    Returns:
        Decorated function with input validation.

    Example:
        >>> from taipanstack.security.validators import validate_email, validate_port
        >>> @validate_inputs(email=validate_email, port=validate_port)
        ... def connect(email: str, port: int) -> None:
        ...     pass
        >>> connect(email="invalid", port=8080)
        ValidationError: Invalid email format: invalid

    """

    def decorator(func: Callable[P, R]) -> Callable[P, R]:
        sig = inspect.signature(func)

        @functools.wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            # Bind and apply defaults on each call
            bound = sig.bind(*args, **kwargs)
            bound.apply_defaults()

            # Validate each parameter that has a validator
            _validate_bound_arguments(bound, validators)

            # Call original function with validated arguments
            return func(*bound.args, **bound.kwargs)  # type: ignore[misc]

        return wrapper

    return decorator


def guard_exceptions(
    *,
    catch: tuple[type[Exception], ...] = (Exception,),
    reraise_as: type[Exception] | None = None,
    default: T | None = None,
    log_errors: bool = True,
) -> Callable[[Callable[P, R]], Callable[P, R | T | None]]:
    """Decorator to safely handle exceptions.

    Catches exceptions and optionally re-raises as a different type
    or returns a default value.

    Args:
        catch: Exception types to catch.
        reraise_as: Exception type to re-raise as (None = don't reraise).
        default: Default value to return if exception caught and not reraised.
        log_errors: Whether to log caught exceptions.

    Returns:
        Decorated function with exception handling.

    Example:
        >>> @guard_exceptions(catch=(IOError,), reraise_as=SecurityError)
        ... def read_file(path: str) -> str:
        ...     return open(path).read()
        >>> read_file("/nonexistent")
        SecurityError: [guard_exceptions] ...

    """

    def decorator(func: Callable[P, R]) -> Callable[P, R | T | None]:
        @functools.wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R | T | None:
            try:
                return func(*args, **kwargs)
            except catch as e:
                _handle_guarded_exception(e, func.__name__, reraise_as, log_errors)
                return default

        return wrapper

    return decorator


def _validate_timeout_seconds(seconds: float) -> None:
    """Validate timeout duration."""
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        raise ValueError("timeout must be a finite positive number")  # noqa: TRY004
    try:
        seconds_f = float(seconds)
    except OverflowError as exc:
        raise ValueError("timeout must be a finite positive number") from exc
    if not math.isfinite(seconds_f) or seconds_f <= 0:
        raise ValueError("timeout must be a finite positive number")


def _is_signal_supported(use_signal: bool) -> bool:
    """Check if signal-based timeout can be used."""
    return (
        use_signal
        and sys.platform != "win32"
        and threading.current_thread() is threading.main_thread()
    )


def timeout(
    seconds: float,
    *,
    use_signal: bool = True,
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Decorator to limit function execution time.

    Uses signal-based timeout on Unix or thread-based on Windows.
    Signal-based is more reliable but only works in main thread.

    Args:
        seconds: Maximum execution time in seconds.
        use_signal: Use signal-based timeout (Unix only, main thread only).

    Returns:
        Decorated function with timeout.

    Example:
        >>> @timeout(5.0)
        ... def slow_operation() -> str:
        ...     import time
        ...     time.sleep(10)
        ...     return "done"
        >>> slow_operation()
        TimeoutError: slow_operation timed out after 5.0 seconds

    """
    # Security Enhancement: explicitly validate bounds using math.isfinite()
    # and check for non-negative limits to prevent silent NaN propagation,
    # unhandled ValueError exceptions from threading/asyncio primitives,
    # or unexpected infinite blocking behaviors.
    _validate_timeout_seconds(seconds)

    def decorator(func: Callable[P, R]) -> Callable[P, R]:
        @functools.wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            if _is_signal_supported(use_signal):
                return _timeout_with_signal(
                    func,
                    seconds,
                    args,
                    dict(kwargs),
                )
            return _timeout_with_thread(
                func,
                seconds,
                args,
                dict(kwargs),
            )

        return wrapper

    return decorator


def _timeout_with_signal(
    func: Callable[..., R],
    seconds: float,
    args: tuple[object, ...],
    kwargs: dict[str, object],
) -> R:
    """Implement timeout using Unix signals."""
    raw_timer = signal.getitimer(signal.ITIMER_REAL)
    prev_remaining, prev_interval = (
        raw_timer if isinstance(raw_timer, tuple) else (0.0, 0.0)
    )
    # Never extend or replace an already-shorter active outer deadline
    if 0 < prev_remaining <= seconds:
        return func(*args, **kwargs)

    def handler(_signum: int, _frame: FrameType | None) -> None:
        raise OperationTimeoutError(seconds, func.__name__)  # type: ignore[misc]

    start = time.monotonic()
    old_handler = signal.signal(signal.SIGALRM, handler)
    try:
        signal.setitimer(signal.ITIMER_REAL, seconds)
        return func(*args, **kwargs)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        if old_handler is not None:
            signal.signal(signal.SIGALRM, old_handler)
        if prev_remaining > 0:
            remaining = max(prev_remaining - (time.monotonic() - start), 1e-6)
            signal.setitimer(signal.ITIMER_REAL, remaining, prev_interval)


def _timeout_with_thread(
    func: Callable[..., R],
    seconds: float,
    args: tuple[object, ...],
    kwargs: dict[str, object],
) -> R:
    """Implement timeout using a bounded daemon thread."""
    try:
        return run_with_daemon_thread_timeout(func, seconds, *args, **kwargs)  # type: ignore[misc]
    except _DaemonThreadTimeoutError:
        raise OperationTimeoutError(seconds, func.__name__) from None  # type: ignore[misc]


def _build_deprecation_message(
    func_name: str, message: str, removal_version: str | None
) -> str:
    """Build the deprecation warning message."""
    msg = f"{func_name} is deprecated."
    if removal_version:
        msg += f" Will be removed in version {removal_version}."
    if message:
        msg += f" {message}"
    return msg


def deprecated(
    message: str = "",
    *,
    removal_version: str | None = None,
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Mark a function as deprecated.

    Emits a warning when the decorated function is called.

    Args:
        message: Additional deprecation message.
        removal_version: Version when function will be removed.

    Returns:
        Decorated function that warns on use.

    Example:
        >>> @deprecated("Use new_function instead", removal_version="2.0")
        ... def old_function() -> None:
        ...     pass

    """

    def decorator(func: Callable[P, R]) -> Callable[P, R]:
        @functools.wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            import warnings

            msg = _build_deprecation_message(func.__name__, message, removal_version)

            warnings.warn(msg, DeprecationWarning, stacklevel=2)
            return func(*args, **kwargs)

        return wrapper

    return decorator


def require_type(
    **type_hints: type,
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Decorator to enforce runtime type checking.

    Validates that arguments match specified types at runtime.

    Args:
        **type_hints: Mapping of parameter names to expected types.

    Returns:
        Decorated function with type checking.

    Example:
        >>> @require_type(name=str, count=int)
        ... def greet(name: str, count: int) -> None:
        ...     print(f"Hello {name}" * count)
        >>> greet(name=123, count=2)
        TypeError: Parameter 'name' expected str, got int

    """

    def decorator(func: Callable[P, R]) -> Callable[P, R]:
        sig = inspect.signature(func)

        @functools.wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            bound = sig.bind(*args, **kwargs)
            bound.apply_defaults()

            _check_bound_types(bound, type_hints)

            return func(*bound.args, **bound.kwargs)  # type: ignore[misc]

        return wrapper

    return decorator
