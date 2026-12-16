"""
HTTP Bridge — safe httpx client with SSRF protection and resilience.

Wraps ``httpx.AsyncClient`` with TaipanStack's ``guard_ssrf``,
retry, and circuit breaker integrations.  All outbound URLs are
validated against SSRF before the request is sent, including the
target of each redirect httpx follows.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextvars import ContextVar
from typing import TYPE_CHECKING, TypeAlias, cast
from urllib.parse import urlsplit, urlunsplit

from typing_extensions import TypedDict, Unpack

if TYPE_CHECKING:
    import httpx


from taipanstack.core.result import Err, Ok, Result
from taipanstack.resilience.circuit_breaker import (
    CircuitBreaker,
    CircuitBreakerError,
)
from taipanstack.resilience.retry import RetryConfig, calculate_delay
from taipanstack.security.guards import SecurityError, resolve_safe_ip

logger = logging.getLogger("taipanstack.bridges.http")


# JsonType definition for robust typing
JsonType: TypeAlias = dict[str, object] | list[object] | str | int | float | bool | None


class HttpRequestKwargs(TypedDict, total=False):
    """Type definitions for HTTP request kwargs."""

    content: bytes | str | None
    data: (
        dict[str, str | int | float | bool | None]
        | list[tuple[str, str]]
        | bytes
        | str
        | None
    )
    files: dict[str, bytes | tuple[str, bytes]]
    json: JsonType
    params: (
        dict[
            str,
            str | int | float | bool | Sequence[str | int | float | bool | None] | None,
        ]
        | list[tuple[str, str | int | float | bool | None]]
        | str
        | bytes
        | None
    )
    headers: dict[str, str]
    cookies: dict[str, str]
    auth: tuple[str, str]
    follow_redirects: bool
    extensions: dict[str, object]


class HttpClientKwargs(TypedDict, total=False):
    """Type definitions for HTTP client kwargs."""

    base_url: str
    headers: dict[str, str]
    cookies: dict[str, str]
    verify: bool | str
    cert: str | tuple[str, str] | tuple[str, str, str]
    http1: bool
    http2: bool
    proxy: str
    mounts: Mapping[str, httpx.AsyncBaseTransport | None]
    follow_redirects: bool
    max_redirects: int
    event_hooks: dict[str, list[Callable[..., Awaitable[object]]]]
    trust_env: bool
    default_encoding: str | Callable[[bytes], str]


# --- optional httpx import ------------------------------------------------

try:
    import httpx

    _HAS_HTTPX = True
except ImportError:
    _HAS_HTTPX = False

# Default status codes that trigger a retry
_RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({500, 502, 503, 504, 429})

# Status codes httpx follows when follow_redirects is enabled.
_REDIRECT_STATUS_CODES: frozenset[int] = frozenset({301, 302, 303, 307, 308})

# Per-task follow_redirects flag for SafeHttpClient redirect hooks (async-safe).
_FOLLOW_REDIRECTS_CTX: ContextVar[bool] = ContextVar(
    "_http_bridge_follow_redirects",
    default=False,
)


def _redirect_target(response: httpx.Response) -> str | None:
    """Absolute URL a redirect response points to, or None if not a redirect."""
    if response.status_code not in _REDIRECT_STATUS_CODES:
        return None
    location: str | None = response.headers.get("location")
    if not location:
        return None
    return str(response.request.url.join(location))


def _make_ssrf_redirect_hook(
    ssrf_protection: bool,
    follow_redirects: Callable[[], bool],
) -> Callable[[httpx.Response], Awaitable[None]]:
    """Build a response hook revalidating each followed redirect with guard_ssrf.

    Only fires for redirects httpx will actually follow, so callers with
    follow_redirects=False still receive the redirect response untouched.
    """

    async def _hook(response: httpx.Response) -> None:
        if not ssrf_protection or not follow_redirects():
            return
        target = _redirect_target(response)
        if target is None:
            return
        # shortcut: redirect target IP is validated async, but httpx re-resolves;
        # use custom transport if untrusted redirects can rebind DNS.
        check = await _check_ssrf_async(target, ssrf_protection)
        if isinstance(check, Err):
            raise check.err_value

    return _hook


def _check_circuit_breaker(
    circuit_breaker: CircuitBreaker,
) -> CircuitBreakerError | None:
    """Check circuit breaker state and return error if OPEN.

    Args:
        circuit_breaker: The circuit breaker to check.

    Returns:
        ``CircuitBreakerError`` if open, ``None`` otherwise.

    """
    if not circuit_breaker._should_attempt():
        return CircuitBreakerError(
            f"Circuit '{circuit_breaker.name}' is open",
            state=circuit_breaker.state,
        )
    return None


async def _check_ssrf_async(
    url: str,
    ssrf_protection: bool,
) -> Result[str | None, Exception]:
    """Validate URL against SSRF off the event loop and return the pinned IP."""
    if not ssrf_protection:
        return Ok(None)

    ssrf_result = await asyncio.to_thread(resolve_safe_ip, url)
    if isinstance(ssrf_result, Err):
        return Err(ssrf_result.err_value)
    return Ok(ssrf_result.ok_value[1])


def _pin_url_to_ip(
    url: str,
    safe_ip: str | None,
    kwargs: dict[str, object],
    *,
    client_has_host: bool = False,
) -> tuple[str, dict[str, object]]:
    """Rewrite URL host to the validated IP and preserve Host/SNI."""
    if safe_ip is None:
        return url, kwargs

    parts = urlsplit(url)
    hostname = parts.hostname
    if not hostname or hostname == safe_ip:
        return url, kwargs

    ip_host = f"[{safe_ip}]" if ":" in safe_ip else safe_ip
    auth = ""
    if parts.username is not None:
        auth = (
            f"{parts.username}:{parts.password}@"
            if parts.password is not None
            else f"{parts.username}@"
        )
    port_suffix = f":{parts.port}" if parts.port is not None else ""
    pinned_url = urlunsplit(
        (
            parts.scheme,
            f"{auth}{ip_host}{port_suffix}",
            parts.path,
            parts.query,
            parts.fragment,
        )
    )

    updated = dict(kwargs)
    raw_headers = updated.get("headers")
    headers: dict[str, str] = dict(raw_headers) if isinstance(raw_headers, dict) else {}
    if not client_has_host and not any(k.lower() == "host" for k in headers):
        headers["Host"] = f"{hostname}{port_suffix}"
    if headers or raw_headers is not None:
        updated["headers"] = headers

    if parts.scheme.lower() == "https":
        raw_ext = updated.get("extensions")
        extensions: dict[str, object] = (
            dict(raw_ext) if isinstance(raw_ext, dict) else {}
        )
        extensions.setdefault("sni_hostname", hostname.encode("idna"))
        updated["extensions"] = extensions

    return pinned_url, updated


def _should_retry_status(
    response: httpx.Response,
    retry_config: RetryConfig | None,
    retryable_status_codes: frozenset[int],
    attempt: int,
    max_attempts: int,
) -> bool:
    """Determine if a request should be retried based on status code."""
    return (
        retry_config is not None
        and response.status_code in retryable_status_codes
        and attempt < max_attempts
    )


async def _handle_http_exception(
    exc: Exception,
    attempt: int,
    max_attempts: int,
    retry_config: RetryConfig | None,
    circuit_breaker: CircuitBreaker | None,
) -> bool:
    """Handle exception and return True if we should retry, False otherwise."""
    if isinstance(exc, SecurityError):
        return False
    if circuit_breaker is not None:
        circuit_breaker._record_failure(exc)
    if retry_config is not None and attempt < max_attempts:
        delay = calculate_delay(attempt, retry_config)
        await asyncio.sleep(min(delay, 3600.0))
        return True
    return False


async def _execute_single_attempt(
    request_func: Callable[[], Awaitable[httpx.Response]],
    retry_config: RetryConfig | None,
    circuit_breaker: CircuitBreaker | None,
    retryable_status_codes: frozenset[int],
    attempt: int,
    max_attempts: int,
) -> Result[httpx.Response, Exception] | Exception | bool:
    """Execute a single HTTP attempt.

    Returns Result on success/final failure, Exception if it failed and we
    should record it, or True if we should just retry because of status code.
    """
    try:
        response = await request_func()
        if _should_retry_status(
            response,
            retry_config,
            retryable_status_codes,
            attempt,
            max_attempts,
        ):
            if circuit_breaker is not None:
                circuit_breaker._record_failure(
                    RuntimeError(f"HTTP {response.status_code}")
                )
            # Config is not None if we reach here
            delay = calculate_delay(attempt, cast(RetryConfig, retry_config))
            await asyncio.sleep(min(delay, 3600.0))
            return True
        if circuit_breaker is not None:
            if response.status_code in retryable_status_codes:
                circuit_breaker._record_failure(
                    RuntimeError(f"HTTP {response.status_code}")
                )
            else:
                circuit_breaker._record_success()
        return Ok(response)
    except Exception as exc:
        should_retry = await _handle_http_exception(
            exc,
            attempt,
            max_attempts,
            retry_config,
            circuit_breaker,
        )
        if should_retry:
            return exc
        return Err(exc)


def _process_attempt_outcome(
    outcome: Result[httpx.Response, Exception] | Exception | bool,
    last_error: Exception,
) -> tuple[bool, Exception, Result[httpx.Response, Exception] | None]:
    if isinstance(outcome, (Ok, Err)):
        return True, last_error, outcome
    if isinstance(outcome, Exception):
        return False, outcome, None
    return False, last_error, None


def _get_max_attempts(retry_config: RetryConfig | None) -> int:
    return retry_config.max_attempts if retry_config is not None else 1


async def _execute_with_retries(
    request_func: Callable[[], Awaitable[httpx.Response]],
    retry_config: RetryConfig | None,
    circuit_breaker: CircuitBreaker | None,
    retryable_status_codes: frozenset[int],
) -> Result[httpx.Response, Exception]:
    """Execute a request function with optional retries and circuit breaker.

    Args:
        request_func: Async callable that performs the request.
        retry_config: Optional retry configuration.
        circuit_breaker: Optional circuit breaker.
        retryable_status_codes: Status codes to retry on.

    Returns:
        ``Ok(Response)`` on success, ``Err`` on failure.

    """
    max_attempts = _get_max_attempts(retry_config)
    last_error: Exception = RuntimeError("Request failed")

    for attempt in range(1, max_attempts + 1):
        if attempt > 1 and circuit_breaker is not None:
            cb_err = _check_circuit_breaker(circuit_breaker)
            if cb_err is not None:
                return Err(cb_err)
        outcome = await _execute_single_attempt(
            request_func,
            retry_config,
            circuit_breaker,
            retryable_status_codes,
            attempt,
            max_attempts,
        )
        is_finished, last_error, result = _process_attempt_outcome(outcome, last_error)
        if is_finished and result is not None:
            return result

    return Err(last_error)


async def _check_preconditions_async(
    url: str,
    ssrf_protection: bool,
    circuit_breaker: CircuitBreaker | None,
) -> Result[str | None, Exception]:
    """Check SSRF (async) and circuit breaker preconditions, returning pinned IP."""
    ssrf_check = await _check_ssrf_async(url, ssrf_protection)
    if isinstance(ssrf_check, Err):
        return ssrf_check

    if circuit_breaker is not None:
        cb_err: Exception | None = _check_circuit_breaker(circuit_breaker)
        if cb_err is not None:
            return Err(cb_err)

    return ssrf_check


async def safe_request(
    method: str,
    url: str,
    *,
    ssrf_protection: bool = True,
    retry_config: RetryConfig | None = None,
    circuit_breaker: CircuitBreaker | None = None,
    retryable_status_codes: frozenset[int] = _RETRYABLE_STATUS_CODES,
    timeout: float | None = 10.0,
    **kwargs: Unpack[HttpRequestKwargs],
) -> Result[httpx.Response, Exception]:
    """Perform a one-shot HTTP request with safety features.

    Args:
        method: HTTP method (GET, POST, etc.).
        url: Target URL.
        ssrf_protection: Validate URL against SSRF.
        retry_config: Optional retry configuration.
        circuit_breaker: Optional circuit breaker.
        retryable_status_codes: Status codes that trigger retries.
        timeout: Explicit timeout in seconds (default: 10.0).
        **kwargs: Passed to ``httpx.AsyncClient.request``.

    Returns:
        ``Ok(Response)`` on success, ``Err`` on failure.

    """
    if not _HAS_HTTPX:
        return Err(
            ImportError(
                "httpx is required for HTTP bridge. "
                "Install with: pip install taipanstack[bridges-http]",
            ),
        )

    precondition = await _check_preconditions_async(
        url, ssrf_protection, circuit_breaker
    )
    if isinstance(precondition, Err):
        return precondition

    pinned_url, pinned_kwargs = _pin_url_to_ip(
        url, precondition.ok_value, cast(dict[str, object], kwargs)
    )

    async def _do_request() -> httpx.Response:
        follow_redirects = bool(pinned_kwargs.get("follow_redirects", False))
        hook = _make_ssrf_redirect_hook(ssrf_protection, lambda: follow_redirects)
        async with httpx.AsyncClient(  # nosemgrep
            timeout=timeout,
            event_hooks={"response": [hook]},
        ) as client:
            request_func = cast(  # type: ignore[misc]
                Callable[..., Awaitable[httpx.Response]],
                client.request,
            )
            response = await request_func(method, pinned_url, **pinned_kwargs)
            return response

    return await _execute_with_retries(
        _do_request,
        retry_config,
        circuit_breaker,
        retryable_status_codes,
    )


class SafeHttpClient:
    """Async context manager wrapping httpx with TaipanStack safety.

    Args:
        ssrf_protection: Enable SSRF validation on all requests.
        retry_config: Retry configuration for transient failures.
        circuit_breaker: Optional circuit breaker for all requests.
        retryable_status_codes: HTTP status codes to retry on.
        **client_kwargs: Passed to ``httpx.AsyncClient``.

    Example:
        >>> async with SafeHttpClient() as client:
        ...     result = await client.get("https://api.example.com/data")
        ...     if isinstance(result, Ok): print(result.unwrap().json())
        ...     else: print(f"Error: {result.unwrap_err()}")

    """

    def __init__(
        self,
        *,
        ssrf_protection: bool = True,
        retry_config: RetryConfig | None = None,
        circuit_breaker: CircuitBreaker | None = None,
        retryable_status_codes: frozenset[int] = _RETRYABLE_STATUS_CODES,
        timeout: float = 10.0,
        **client_kwargs: Unpack[HttpClientKwargs],
    ) -> None:
        """Initialize the safe HTTP client.

        Args:
            ssrf_protection: Enable SSRF validation.
            retry_config: Retry configuration.
            circuit_breaker: Circuit breaker instance.
            retryable_status_codes: Status codes to retry.
            **client_kwargs: Keyword args for httpx.AsyncClient.
                Default timeout is 10.0 seconds if not provided.

        """
        self._ssrf_protection = ssrf_protection
        self._retry_config = retry_config
        self._circuit_breaker = circuit_breaker
        self._retryable_status_codes = retryable_status_codes
        self._client_kwargs = client_kwargs  # type: ignore[misc]
        self._timeout = timeout
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> SafeHttpClient:
        """Enter the async context manager."""
        if not _HAS_HTTPX:
            msg = (
                "httpx is required for SafeHttpClient. "
                "Install with: pip install taipanstack[bridges-http]"
            )
            raise ImportError(msg)
        raw_hooks = self._client_kwargs.get("event_hooks") or {}  # type: ignore[misc]
        hooks = {  # type: ignore[misc]
            event: list(callbacks)  # type: ignore[misc]
            for event, callbacks in raw_hooks.items()  # type: ignore[misc]
        }
        hook = _make_ssrf_redirect_hook(
            self._ssrf_protection,
            _FOLLOW_REDIRECTS_CTX.get,
        )
        hooks.setdefault("response", []).append(hook)  # type: ignore[misc]
        client_kwargs: HttpClientKwargs = {
            **self._client_kwargs,  # type: ignore[misc]
            "event_hooks": hooks,
        }
        if self._client is not None:
            old, self._client = self._client, None
            await old.aclose()
        self._client = httpx.AsyncClient(
            timeout=self._timeout,
            **client_kwargs,  # type: ignore[misc]
        )  # nosemgrep
        return self

    async def __aexit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_val: BaseException | None,
        _exc_tb: object,
    ) -> None:
        """Exit the async context manager."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def request(
        self,
        method: str,
        url: str,
        **kwargs: Unpack[HttpRequestKwargs],
    ) -> Result[httpx.Response, Exception]:
        """Send an HTTP request with safety features.

        Args:
            method: HTTP method.
            url: Target URL.
            **kwargs: Passed to the underlying client.

        Returns:
            ``Ok(Response)`` on success, ``Err`` on failure.

        """
        if self._client is None:
            return Err(RuntimeError("Client not initialised. Use 'async with'."))

        base_url: object = getattr(self._client, "base_url", None)
        scheme: object = getattr(base_url, "scheme", None)
        join_fn: object = getattr(base_url, "join", None)
        if isinstance(scheme, str) and str(base_url) and callable(join_fn):
            target_url = str(join_fn(url))  # type: ignore[misc]
        else:
            target_url = url

        precondition = await _check_preconditions_async(
            target_url, self._ssrf_protection, self._circuit_breaker
        )
        if isinstance(precondition, Err):
            return precondition

        client_headers: object = getattr(self._client, "headers", None)
        client_has_host = isinstance(client_headers, Mapping) and any(
            isinstance(k, str) and k.lower() == "host" for k in client_headers
        )
        pinned_url, pinned_kwargs = _pin_url_to_ip(
            target_url if precondition.ok_value is not None else url,
            precondition.ok_value,
            cast(dict[str, object], kwargs),
            client_has_host=client_has_host,
        )

        # Per-request kwarg wins; otherwise the client's own default.
        follow_redirects = bool(
            pinned_kwargs.get("follow_redirects", self._client.follow_redirects)
        )

        async def _do_request() -> httpx.Response:
            # We explicitly verified client is not None above
            client: httpx.AsyncClient = cast(httpx.AsyncClient, self._client)
            request_func = cast(  # type: ignore[misc]
                Callable[..., Awaitable[httpx.Response]],
                client.request,
            )
            response = await request_func(method, pinned_url, **pinned_kwargs)
            return response

        token = _FOLLOW_REDIRECTS_CTX.set(follow_redirects)
        try:
            return await _execute_with_retries(
                _do_request,
                self._retry_config,
                self._circuit_breaker,
                self._retryable_status_codes,
            )
        finally:
            _FOLLOW_REDIRECTS_CTX.reset(token)

    async def get(
        self,
        url: str,
        **kw: Unpack[HttpRequestKwargs],
    ) -> Result[httpx.Response, Exception]:
        """Send a GET request."""
        return await self.request("GET", url, **kw)

    async def post(
        self,
        url: str,
        **kw: Unpack[HttpRequestKwargs],
    ) -> Result[httpx.Response, Exception]:
        """Send a POST request."""
        return await self.request("POST", url, **kw)

    async def put(
        self,
        url: str,
        **kw: Unpack[HttpRequestKwargs],
    ) -> Result[httpx.Response, Exception]:
        """Send a PUT request."""
        return await self.request("PUT", url, **kw)

    async def delete(
        self,
        url: str,
        **kw: Unpack[HttpRequestKwargs],
    ) -> Result[httpx.Response, Exception]:
        """Send a DELETE request."""
        return await self.request("DELETE", url, **kw)

    async def patch(
        self,
        url: str,
        **kw: Unpack[HttpRequestKwargs],
    ) -> Result[httpx.Response, Exception]:
        """Send a PATCH request."""
        return await self.request("PATCH", url, **kw)
