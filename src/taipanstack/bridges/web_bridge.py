"""
Web Bridge — ASGI middleware for rate limiting and security headers.

Provides a framework-agnostic ASGI middleware that integrates
TaipanStack's rate limiter and security headers into any ASGI
application (FastAPI, Litestar, Starlette, etc.).
"""

from __future__ import annotations

import json
import logging
import math
from collections import OrderedDict
from collections.abc import Awaitable, Callable, MutableMapping
from dataclasses import dataclass
from typing import Literal, TypeAlias, TypeVar

from taipanstack.core.result import Ok, Result
from taipanstack.utils.rate_limit import RateLimiter

logger = logging.getLogger("taipanstack.bridges.web")

T = TypeVar("T")

# ASGI type aliases
Scope: TypeAlias = MutableMapping[str, object]
Receive: TypeAlias = Callable[[], Awaitable[MutableMapping[str, object]]]
Send: TypeAlias = Callable[[MutableMapping[str, object]], Awaitable[None]]
ASGIApp: TypeAlias = Callable[[Scope, Receive, Send], Awaitable[None]]


@dataclass(frozen=True)
class SecurityHeadersConfig:
    """Configuration for security response headers.

    Attributes:
        x_content_type_options: Value for X-Content-Type-Options.
        x_frame_options: Value for X-Frame-Options.
        x_xss_protection: Value for X-XSS-Protection.
        strict_transport_security: Value for Strict-Transport-Security.
        referrer_policy: Value for Referrer-Policy.
        content_security_policy: Value for Content-Security-Policy.

    """

    x_content_type_options: Literal["nosniff"] = "nosniff"
    x_frame_options: Literal["DENY", "SAMEORIGIN"] = "DENY"
    x_xss_protection: Literal["1; mode=block", "0"] = "1; mode=block"
    strict_transport_security: str = "max-age=31536000; includeSubDomains"
    referrer_policy: Literal[
        "no-referrer",
        "no-referrer-when-downgrade",
        "origin",
        "origin-when-cross-origin",
        "same-origin",
        "strict-origin",
        "strict-origin-when-cross-origin",
        "unsafe-url",
    ] = "strict-origin-when-cross-origin"
    content_security_policy: str = "default-src 'self'"

    def to_headers(self) -> list[tuple[bytes, bytes]]:
        """Convert config to ASGI header pairs.

        Returns:
            List of (name, value) byte tuples.

        """
        return [
            (b"x-content-type-options", self.x_content_type_options.encode()),
            (b"x-frame-options", self.x_frame_options.encode()),
            (b"x-xss-protection", self.x_xss_protection.encode()),
            (
                b"strict-transport-security",
                self.strict_transport_security.encode(),
            ),
            (b"referrer-policy", self.referrer_policy.encode()),
            (b"content-security-policy", self.content_security_policy.encode()),
        ]


def result_to_response(
    result: Result[T, Exception],
    *,
    status_ok: int = 200,
    status_err: int = 500,
    include_error_details: bool = False,
) -> dict[str, object]:
    """Convert a ``Result`` to a JSON-friendly response dict.

    Args:
        result: The Result to convert.
        status_ok: HTTP status for ``Ok`` values.
        status_err: HTTP status for ``Err`` values.

    Returns:
        Dict with ``status``, ``data``/``error`` keys.

    Example:
        >>> result_to_response(Ok({"id": 1}))
        {"status": 200, "data": {"id": 1}}

    """
    if isinstance(result, Ok):
        return {"status": status_ok, "data": result.ok_value}
    error_msg = (
        str(result.err_value) if include_error_details else "Internal server error"
    )
    return {"status": status_err, "error": error_msg}


async def _send_json_response(
    send: Send,
    *,
    status: int,
    body: dict[str, object],
    extra_headers: list[tuple[bytes, bytes]] | None = None,
) -> None:
    """Send a JSON response via ASGI send.

    Args:
        send: ASGI send callable.
        status: HTTP status code.
        body: JSON-serializable body.
        extra_headers: Additional headers to include.

    """
    payload = json.dumps(body).encode("utf-8")
    headers: list[tuple[bytes, bytes]] = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(payload)).encode()),
    ]
    if extra_headers:
        headers.extend(extra_headers)

    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": headers,
        },
    )
    await send(
        {
            "type": "http.response.body",
            "body": payload,
        },
    )


def _default_client_key(scope: Scope) -> str:
    """Extract client IP address from an ASGI scope."""
    client = scope.get("client")
    if isinstance(client, (tuple, list)) and client and isinstance(client[0], str):
        return client[0]
    return "unknown"


class TaipanMiddleware:
    """ASGI middleware providing rate limiting and security headers.

    Args:
        app: The wrapped ASGI application.
        rate_limiter: Optional rate limiter instance.
        security_headers: Whether to inject security headers.
        headers_config: Custom security headers configuration.

    Example:
        >>> from taipanstack.utils.rate_limit import RateLimiter
        >>> app = TaipanMiddleware(
        ...     my_asgi_app,
        ...     rate_limiter=RateLimiter(max_calls=100, time_window=60),
        ...     security_headers=True,
        ... )

    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        rate_limiter: RateLimiter | None = None,
        security_headers: bool = True,
        headers_config: SecurityHeadersConfig | None = None,
        per_client: bool = True,
        key_func: Callable[[Scope], str] | None = None,
        max_rate_limit_keys: int = 10_000,
    ) -> None:
        """Initialize the middleware.

        Args:
            app: ASGI application to wrap.
            rate_limiter: Optional rate limiter template or shared instance.
            security_headers: Inject security headers.
            headers_config: Custom headers config.
            per_client: Isolate rate-limit buckets per client key (default True).
            key_func: Extracts a client key from ASGI scope (defaults to client IP).
            max_rate_limit_keys: Max tracked client buckets before LRU eviction.

        """
        if max_rate_limit_keys < 1:
            raise ValueError("max_rate_limit_keys must be >= 1")
        self._app = app
        self._rate_limiter = rate_limiter
        self._security_headers = security_headers
        self._headers_config = headers_config or SecurityHeadersConfig()
        self._key_func = key_func or _default_client_key
        self._max_rate_limit_keys = max_rate_limit_keys
        params = self._extract_limiter_params(rate_limiter)
        self._retry_after = (
            max(1, math.ceil(params[1] / params[0])) if params is not None else 1
        )
        self._per_client_params: tuple[int, float] | None = (
            params if per_client and type(rate_limiter) is RateLimiter else None
        )
        # shortcut: in-memory LRU per-client buckets;
        # multi-worker deploys need a shared store (e.g. Redis)
        self._client_limiters: OrderedDict[str, RateLimiter] = OrderedDict()

    @staticmethod
    def _extract_limiter_params(
        rate_limiter: RateLimiter | None,
    ) -> tuple[int, float] | None:
        """Return (capacity, time_window) if rate_limiter has finite params."""
        time_window: object = getattr(rate_limiter, "time_window", None)
        capacity: object = getattr(rate_limiter, "capacity", None)
        if (
            isinstance(time_window, (int, float))
            and isinstance(capacity, (int, float))
            and capacity >= 1
            and time_window > 0
            and math.isfinite(time_window)
            and math.isfinite(capacity)
        ):
            return int(capacity), float(time_window)
        return None

    def _resolve_limiter(self, scope: Scope) -> RateLimiter | None:
        """Resolve the global or per-client rate limiter for a request."""
        if self._per_client_params is None:
            return self._rate_limiter

        key = self._key_func(scope)
        limiter = self._client_limiters.get(key)
        if limiter is not None:
            self._client_limiters.move_to_end(key)
            return limiter

        if len(self._client_limiters) >= self._max_rate_limit_keys:
            self._client_limiters.popitem(last=False)
        capacity, time_window = self._per_client_params
        limiter = RateLimiter(max_calls=capacity, time_window=time_window)
        self._client_limiters[key] = limiter
        return limiter

    def _wrap_send_with_security_headers(self, send: Send) -> Send:
        """Wrap the send callable to inject security headers if enabled.

        Args:
            send: The original ASGI send callable.

        Returns:
            The wrapped ASGI send callable.

        """
        if not self._security_headers:
            return send

        extra_headers = self._headers_config.to_headers()

        async def send_with_headers(message: MutableMapping[str, object]) -> None:
            if message.get("type") == "http.response.start":
                headers = message.get("headers")
                existing: list[tuple[bytes, bytes]] = (
                    list(headers) if isinstance(headers, (list, tuple)) else []
                )
                existing_names: set[bytes] = {
                    k.lower() for k, _ in existing if isinstance(k, bytes)
                }
                existing.extend(
                    (k, v) for k, v in extra_headers if k.lower() not in existing_names
                )
                message["headers"] = existing
            await send(message)

        return send_with_headers

    async def _handle_rate_limit(self, scope: Scope, send: Send) -> bool:
        """Apply rate limiting and send response if exceeded.

        Args:
            scope: ASGI scope dict.
            send: ASGI send callable.

        Returns:
            True if rate limit was exceeded, False otherwise.

        """
        limiter = self._resolve_limiter(scope)
        if limiter is None or limiter.consume():
            return False

        logger.warning("Rate limit exceeded for request")
        extra_headers: list[tuple[bytes, bytes]] = [
            (b"retry-after", str(self._retry_after).encode()),
        ]
        if self._security_headers:
            extra_headers.extend(self._headers_config.to_headers())
        await _send_json_response(
            send,
            status=429,
            body={"error": "Rate limit exceeded", "retry_after": self._retry_after},
            extra_headers=extra_headers,
        )
        return True

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        """Process an ASGI request.

        Args:
            scope: ASGI scope dict.
            receive: ASGI receive callable.
            send: ASGI send callable.

        """
        # Only handle HTTP requests
        if scope.get("type") != "http":
            await self._app(scope, receive, send)
            return

        # Rate limiting
        if await self._handle_rate_limit(scope, send):
            return

        # Wrap send to inject security headers
        send = self._wrap_send_with_security_headers(send)

        response_started = False

        async def tracked_send(message: MutableMapping[str, object]) -> None:
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        # Call the actual application
        try:
            await self._app(scope, receive, tracked_send)
        except Exception as exc:
            logger.exception("Unhandled exception in ASGI app", exc_info=exc)
            if response_started:
                raise
            await _send_json_response(
                send,
                status=500,
                body={"error": "Internal server error"},
            )
