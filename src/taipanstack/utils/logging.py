"""
Structured logging with context.

Provides a configured logger with support for structured output,
context propagation, and proper formatting.
"""

import json
import logging
import re
import sys
from collections.abc import Iterator, MutableMapping
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime
from functools import lru_cache
from typing import Literal, TypeVar, cast

from taipanstack.utils.context import get_correlation_id

try:
    import structlog

    HAS_STRUCTLOG = True
except ImportError:
    HAS_STRUCTLOG = False


# Default log format
DEFAULT_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
JSON_FORMAT = (
    '{"timestamp": "%(asctime)s", "level": "%(levelname)s", '
    '"logger": "%(name)s", "message": "%(message)s"}'
)

SENSITIVE_KEY_PATTERNS: tuple[str, ...] = (
    "password",
    "secret",
    "token",
    "authorization",
    "api_key",
)

# Pre-compile the regex for O(1) checks per key instead of O(N*M)
_SENSITIVE_KEY_REGEX = (
    re.compile("|".join(map(re.escape, SENSITIVE_KEY_PATTERNS)), re.IGNORECASE)
    if SENSITIVE_KEY_PATTERNS
    else None
)

REDACTED_VALUE = "***REDACTED***"
MAX_REDACT_DEPTH = 100
MAX_DEPTH_VALUE = "***MAX_DEPTH_REACHED***"


@lru_cache(maxsize=1024)  # type: ignore[misc]
def _is_sensitive(key: object, regex: re.Pattern[str] | None) -> bool:
    """Check if a key is sensitive using cached regex matching.

    Args:
        key: The key to check.
        regex: The regex pattern to use for matching.

    Returns:
        True if the key is a string and sensitive, False otherwise.

    """
    if regex is None:
        return False
    if not isinstance(key, str):
        return False
    return bool(regex.search(key))


KT = TypeVar("KT")
VT = TypeVar("VT")


def _redact_mapping(
    obj: MutableMapping[KT, VT],
    seen: set[int],
    depth: int = 0,
) -> dict[KT, object]:
    """Redact a mapping object."""
    obj_id = id(obj)
    seen.add(obj_id)
    try:
        return {
            k: (
                REDACTED_VALUE
                if _is_sensitive(k, _SENSITIVE_KEY_REGEX)
                else _redact(v, seen, depth + 1)
            )
            for k, v in obj.items()
        }
    finally:
        seen.discard(obj_id)


def _redact_list(obj: list[VT], seen: set[int], depth: int = 0) -> list[object]:
    """Redact a list object."""
    obj_id = id(obj)
    seen.add(obj_id)
    try:
        return [_redact(item, seen, depth + 1) for item in obj]
    finally:
        seen.discard(obj_id)


def _redact_tuple(
    obj: tuple[VT, ...], seen: set[int], depth: int = 0
) -> tuple[object, ...]:
    """Redact a tuple object."""
    obj_id = id(obj)
    seen.add(obj_id)
    try:
        return tuple(_redact(item, seen, depth + 1) for item in obj)
    finally:
        seen.discard(obj_id)


def _is_unhashable(item: object) -> bool:
    try:
        hash(item)
        return False
    except TypeError:
        return True


def _redact_set(
    obj: set[VT], seen: set[int], depth: int = 0
) -> set[object] | list[object]:
    """Redact a set object."""
    obj_id = id(obj)
    seen.add(obj_id)
    try:
        redacted_items = [_redact(item, seen, depth + 1) for item in obj]
        if any(_is_unhashable(item) for item in redacted_items):
            return redacted_items
        return set(redacted_items)
    finally:
        seen.discard(obj_id)


def _redact_iterable(obj: object, seen: set[int], depth: int = 0) -> object:
    """Dispatch redaction based on iterable type."""
    if isinstance(obj, list):
        return _redact_list(obj, seen, depth)
    if isinstance(obj, tuple):
        return _redact_tuple(obj, seen, depth)
    if isinstance(obj, set):
        return _redact_set(obj, seen, depth)
    return obj


def _redact_collection(obj: object, seen: set[int], depth: int = 0) -> object:
    """Dispatch redaction based on collection type."""
    if isinstance(obj, MutableMapping):
        return _redact_mapping(cast(MutableMapping[object, object], obj), seen, depth)

    return _redact_iterable(obj, seen, depth)


def _check_redact_early_returns(obj: object, depth: int) -> tuple[bool, object]:
    """Check early return conditions for _redact."""
    if depth > MAX_REDACT_DEPTH:
        return True, MAX_DEPTH_VALUE
    if _SENSITIVE_KEY_REGEX is None:
        return True, obj
    return False, obj


def _redact(obj: object, seen: set[int] | None = None, depth: int = 0) -> object:
    """Redact sensitive data recursively with circular reference protection.

    Args:
        obj: The object to redact.
        seen: Set of IDs of already processed containers.
        depth: The current recursion depth.

    Returns:
        A new object with sensitive data redacted.

    """
    should_return, val = _check_redact_early_returns(obj, depth)
    if should_return:
        return val

    seen_set = set() if seen is None else seen

    # Detect circular references
    if id(obj) in seen_set:
        return REDACTED_VALUE

    return _redact_collection(obj, seen_set, depth)


def _redact_dict(d: MutableMapping[str, object]) -> None:
    """Redact sensitive keys in a dictionary in-place (top-level only).

    Note: Nested structures are replaced with redacted copies to prevent
    shared state mutation.

    Args:
        d: The dictionary to redact.

    """
    if _SENSITIVE_KEY_REGEX is None:
        return

    for key, value in list(d.items()):
        if _is_sensitive(key, _SENSITIVE_KEY_REGEX):
            d[key] = REDACTED_VALUE
        else:
            d[key] = _redact(value)


def mask_sensitive_data_processor(
    _logger: object,
    _method: str,
    event_dict: MutableMapping[str, object],
) -> MutableMapping[str, object]:
    """Mask sensitive data in structlog event dictionaries.

    Intercept the *event_dict* produced by structlog and replace the
    value of any key whose name contains a sensitive substring with
    ``"***REDACTED***"``.  Matching is case-insensitive.

    Args:
        _logger: The wrapped logger object (unused, required by structlog).
        _method: The name of the log method called (unused, required by structlog).
        event_dict: The structured event dictionary.

    Returns:
        The event dictionary with sensitive values masked.

    """
    _redact_dict(event_dict)
    return event_dict


def correlation_id_processor(
    _logger: object,
    _method: str,
    event_dict: MutableMapping[str, object],
) -> MutableMapping[str, object]:
    """Structlog processor to inject correlation ID into events.

    Args:
        _logger: The wrapped logger object.
        _method: The name of the log method called.
        event_dict: The structured event dictionary.

    Returns:
        The event dictionary with correlation_id injected if sets.

    """
    correlation_id = get_correlation_id()
    if correlation_id is not None:
        event_dict["correlation_id"] = correlation_id
    return event_dict


class StackLogger:
    """Enhanced logger with context support.

    Provides a wrapper around standard logging with additional features
    like context propagation and structured output support.

    Attributes:
        name: Logger name.
        level: Current log level.

    """

    def __init__(
        self,
        name: str = "taipanstack",
        level: str = "INFO",
        *,
        use_structured: bool = False,
    ) -> None:
        """Initialize the logger.

        Args:
            name: Logger name.
            level: Log level (DEBUG, INFO, WARNING, ERROR, CRITICAL).
            use_structured: Use structured logging if structlog is available.

        """
        self.name = name
        self.level = level
        resolved_level = _resolve_log_level(level)
        self._context: dict[str, object] = {}

        if use_structured and HAS_STRUCTLOG:
            self._logger = structlog.get_logger(name)  # type: ignore[misc]
            self._structured = True
        else:
            self._logger = logging.getLogger(name)
            self._logger.setLevel(resolved_level)  # type: ignore[misc]
            self._structured = False

    def bind(self, **context: object) -> "StackLogger":
        """Add context to logger.

        Args:
            **context: Key-value pairs to add to context.

        Returns:
            Self for chaining.

        """
        self._context.update(context)
        if self._structured and HAS_STRUCTLOG:
            self._logger = self._logger.bind(**context)  # type: ignore[misc]
        return self

    def unbind(self, *keys: str) -> "StackLogger":
        """Remove context keys.

        Args:
            *keys: Keys to remove from context.

        Returns:
            Self for chaining.

        """
        for key in keys:
            self._context.pop(key, None)
        if self._structured and HAS_STRUCTLOG:
            self._logger = self._logger.unbind(*keys)  # type: ignore[misc]
        return self

    def _format_message(self, message: str, **kwargs: object) -> str:
        """Format message with context.

        Args:
            message: The log message.
            **kwargs: Additional context for this message.

        Returns:
            Formatted message string.

        """
        if not kwargs and not self._context:
            return message

        context = {**self._context, **kwargs}
        _redact_dict(context)

        context_str = " ".join(f"{k}={v}" for k, v in context.items())
        return f"{message} | {context_str}"

    def debug(self, message: str, **kwargs: object) -> None:
        """Log a debug message.

        Args:
            message: The message to log.
            **kwargs: Additional context.

        """
        if self._structured:
            self._logger.debug(message, **kwargs)  # type: ignore[misc]
        else:
            self._logger.debug(self._format_message(message, **kwargs))  # type: ignore[misc]

    def info(self, message: str, **kwargs: object) -> None:
        """Log an info message.

        Args:
            message: The message to log.
            **kwargs: Additional context.

        """
        if self._structured:
            self._logger.info(message, **kwargs)  # type: ignore[misc]
        else:
            self._logger.info(self._format_message(message, **kwargs))  # type: ignore[misc]

    def warning(self, message: str, **kwargs: object) -> None:
        """Log a warning message.

        Args:
            message: The message to log.
            **kwargs: Additional context.

        """
        if self._structured:
            self._logger.warning(message, **kwargs)  # type: ignore[misc]
        else:
            self._logger.warning(self._format_message(message, **kwargs))  # type: ignore[misc]

    def error(self, message: str, **kwargs: object) -> None:
        """Log an error message.

        Args:
            message: The message to log.
            **kwargs: Additional context.

        """
        if self._structured:
            self._logger.error(message, **kwargs)  # type: ignore[misc]
        else:
            self._logger.error(self._format_message(message, **kwargs))  # type: ignore[misc]

    def critical(self, message: str, **kwargs: object) -> None:
        """Log a critical message.

        Args:
            message: The message to log.
            **kwargs: Additional context.

        """
        if self._structured:
            self._logger.critical(message, **kwargs)  # type: ignore[misc]
        else:
            self._logger.critical(self._format_message(message, **kwargs))  # type: ignore[misc]

    def exception(self, message: str, **kwargs: object) -> None:
        """Log an exception with traceback.

        Args:
            message: The message to log.
            **kwargs: Additional context.

        """
        if self._structured:
            self._logger.exception(message, **kwargs)  # type: ignore[misc]
        else:
            self._logger.exception(self._format_message(message, **kwargs))  # type: ignore[misc]


class _JsonFormatter(logging.Formatter):
    """Format log records as properly escaped JSON."""

    def format(self, record: logging.LogRecord) -> str:
        """Serialize the log record to a valid JSON string."""
        payload: dict[str, str] = {
            "timestamp": self.formatTime(record),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        if record.stack_info:
            payload["stack_info"] = self.formatStack(record.stack_info)
        return json.dumps(payload)


def _resolve_log_level(level: int | str) -> int:
    """Resolve a string or int log level, rejecting invalid values."""
    if isinstance(level, bool):
        raise TypeError(f"Invalid log level: {level!r}")
    if isinstance(level, int):
        return level
    if not isinstance(level, str):
        raise TypeError(f"Invalid log level: {level!r}")
    resolved = logging.getLevelNamesMapping().get(level.upper())
    if resolved is None:
        raise ValueError(f"Invalid log level: {level!r}")
    return resolved


def _build_handlers(
    log_file: str | None,
    formatter: logging.Formatter | None = None,
) -> list[logging.Handler]:
    """Build stdout and optional file handlers."""
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_file:
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    if formatter is not None:
        for handler in handlers:
            handler.setFormatter(formatter)
    return handlers


def _configure_structlog(
    *,
    level: int | str | None = None,
    log_file: str | None = None,
) -> None:
    """Configure structlog with default processors and settings."""
    if level is not None or log_file is not None:
        resolved_level = (
            _resolve_log_level(level) if level is not None else logging.INFO
        )
        logging.basicConfig(
            level=resolved_level,
            handlers=_build_handlers(log_file),
            force=True,
        )

    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            structlog.stdlib.add_logger_name,
            structlog.stdlib.add_log_level,  # type: ignore[misc]
            structlog.processors.TimeStamper(fmt="iso"),
            correlation_id_processor,
            mask_sensitive_data_processor,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.UnicodeDecoder(),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
    )


def _get_formatter(format_type: str) -> logging.Formatter:
    """Get the appropriate log formatter."""
    if format_type == "simple":
        return logging.Formatter("%(levelname)s: %(message)s")
    if format_type == "json":
        return _JsonFormatter()
    return logging.Formatter(DEFAULT_FORMAT)


def setup_logging(
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO",
    *,
    format_type: Literal["simple", "detailed", "json"] = "detailed",
    log_file: str | None = None,
    use_structured: bool = False,
) -> None:
    """Configure the root logger.

    Args:
        level: Log level to set.
        format_type: Output format type.
        log_file: Optional file to log to.
        use_structured: Use structlog if available.

    """
    if use_structured and HAS_STRUCTLOG:
        _configure_structlog(level=level, log_file=log_file)
        return

    resolved_level = _resolve_log_level(level)
    handlers = _build_handlers(log_file, _get_formatter(format_type))
    logging.basicConfig(
        level=resolved_level,
        handlers=handlers,
        force=True,
    )


def get_logger(
    name: str = "taipanstack",
    *,
    level: str = "INFO",
    use_structured: bool = False,
) -> StackLogger:
    """Get a configured logger instance.

    Args:
        name: Logger name.
        level: Log level.
        use_structured: Use structlog if available.

    Returns:
        Configured StackLogger instance.

    Example:
        >>> logger = get_logger("my_module")
        >>> logger.bind(request_id="123").info("Processing request")

    """
    return StackLogger(name, level, use_structured=use_structured)


_LOG_OPERATION_LEVELS: frozenset[str] = frozenset(
    {"debug", "info", "warning", "error", "critical"}
)


def log_operation(
    operation: str,
    *,
    logger: StackLogger | None = None,
    level: str = "INFO",
    expected_exceptions: tuple[type[Exception], ...] | type[Exception] = Exception,
) -> AbstractContextManager[StackLogger]:
    """Context manager for logging operations.

    Args:
        operation: Name of the operation.
        logger: Logger to use (creates one if not provided).
        level: Log level for messages.
        expected_exceptions: Exceptions to catch and log as failures.

    Yields:
        The logger instance.

    Example:
        >>> with log_operation("setup") as logger:
        ...     logger.info("Setting up environment")

    """
    if not isinstance(level, str) or level.lower() not in _LOG_OPERATION_LEVELS:
        raise ValueError(f"Invalid log level: {level!r}")
    level_name = level.lower()

    @contextmanager
    def _log_context() -> Iterator[StackLogger]:
        nonlocal logger
        if logger is None:
            logger = get_logger()

        start_time = datetime.now(UTC)
        logger.bind(operation=operation)

        log_method = getattr(logger, level_name)  # type: ignore[misc]
        log_method(f"Starting: {operation}")

        try:
            yield logger
            duration = (datetime.now(UTC) - start_time).total_seconds()
            log_method(f"Completed: {operation}", duration_seconds=duration)
        except expected_exceptions as e:
            duration = (datetime.now(UTC) - start_time).total_seconds()
            logger.exception(
                f"Failed: {operation}",
                duration_seconds=duration,
                error=str(e),
            )
            raise
        finally:
            logger.unbind("operation")

    return _log_context()
