"""Tests for the HTTP Bridge."""

from unittest.mock import ANY, AsyncMock, MagicMock, patch

import httpx
import pytest

from taipanstack.core.result import Err, Ok
from taipanstack.resilience.circuit_breaker import CircuitBreaker
from taipanstack.resilience.retry import RetryConfig
from taipanstack.security.guards import SecurityError


class TestSafeRequest:
    """Tests for the safe_request standalone function."""

    @pytest.mark.asyncio
    async def test_bridge_http_timeout_default_passed(self) -> None:
        """Verifies that safe_request passes default timeout to httpx.AsyncClient."""
        from taipanstack.bridges.http_bridge import safe_request

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_client = AsyncMock()
        mock_client.request = AsyncMock(return_value=mock_response)
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with (
            patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
            patch(
                "taipanstack.bridges.http_bridge.resolve_safe_ip",
                return_value=Ok(("https://example.com", "93.184.216.34")),
            ),
            patch("taipanstack.bridges.http_bridge.httpx") as mock_httpx,
        ):
            mock_httpx.AsyncClient.return_value = mock_client
            result = await safe_request("GET", "https://example.com")

        assert isinstance(result, Ok)
        mock_httpx.AsyncClient.assert_called_once_with(
            timeout=10.0, event_hooks={"response": [ANY]}
        )
        mock_client.request.assert_awaited_once_with(
            "GET",
            "https://93.184.216.34",
            headers={"Host": "example.com"},
            extensions={"sni_hostname": b"example.com"},
        )

    @pytest.mark.asyncio
    async def test_bridge_http_timeout_custom_passed(self) -> None:
        """Verifies that safe_request passes custom timeout to httpx.AsyncClient."""
        from taipanstack.bridges.http_bridge import safe_request

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_client = AsyncMock()
        mock_client.request = AsyncMock(return_value=mock_response)
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with (
            patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
            patch(
                "taipanstack.bridges.http_bridge.resolve_safe_ip",
                return_value=Ok(("https://example.com", "93.184.216.34")),
            ),
            patch("taipanstack.bridges.http_bridge.httpx") as mock_httpx,
        ):
            mock_httpx.AsyncClient.return_value = mock_client
            result = await safe_request("GET", "https://example.com", timeout=5.0)

        assert isinstance(result, Ok)
        mock_httpx.AsyncClient.assert_called_once_with(
            timeout=5.0, event_hooks={"response": [ANY]}
        )
        mock_client.request.assert_awaited_once_with(
            "GET",
            "https://93.184.216.34",
            headers={"Host": "example.com"},
            extensions={"sni_hostname": b"example.com"},
        )

    @pytest.mark.asyncio
    async def test_bridge_http_no_httpx_returns_err(self) -> None:
        """Returns Err when httpx is not installed."""
        from taipanstack.bridges.http_bridge import safe_request

        with patch("taipanstack.bridges.http_bridge._HAS_HTTPX", False):
            result = await safe_request("GET", "https://example.com")
        assert isinstance(result, Err)
        assert isinstance(result.err_value, ImportError)

    @pytest.mark.asyncio
    async def test_bridge_http_ssrf_blocks_private_ip(self) -> None:
        """SSRF protection blocks requests to private IPs."""
        from taipanstack.bridges.http_bridge import safe_request

        with patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True):
            result = await safe_request("GET", "http://127.0.0.1/admin")
        assert isinstance(result, Err)
        assert isinstance(result.err_value, SecurityError)

    @pytest.mark.asyncio
    async def test_bridge_http_ssrf_disabled(self) -> None:
        """Requests pass when SSRF protection is disabled."""
        from taipanstack.bridges.http_bridge import safe_request

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_client = AsyncMock()
        mock_client.request = AsyncMock(return_value=mock_response)
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with (
            patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
            patch("taipanstack.bridges.http_bridge.httpx") as mock_httpx,
        ):
            mock_httpx.AsyncClient.return_value = mock_client
            result = await safe_request(
                "GET", "http://127.0.0.1/test", ssrf_protection=False
            )
        assert isinstance(result, Ok)

    @pytest.mark.asyncio
    async def test_bridge_http_ssrf_ok_path_calls_request(
        self,
    ) -> None:
        """SSRF-enabled requests proceed when the guard returns Ok."""
        from taipanstack.bridges.http_bridge import safe_request

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_client = AsyncMock()
        mock_client.request = AsyncMock(return_value=mock_response)
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with (
            patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
            patch(
                "taipanstack.bridges.http_bridge.resolve_safe_ip",
                return_value=Ok(("https://example.com", "93.184.216.34")),
            ),
            patch("taipanstack.bridges.http_bridge.httpx") as mock_httpx,
        ):
            mock_httpx.AsyncClient.return_value = mock_client
            result = await safe_request("GET", "https://example.com")

        assert isinstance(result, Ok)
        mock_client.request.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_bridge_http_circuit_breaker_open_returns_err(
        self,
    ) -> None:
        """Returns Err when circuit breaker is OPEN."""
        from taipanstack.bridges.http_bridge import safe_request

        breaker = CircuitBreaker(name="test", failure_threshold=1)
        # Trip the breaker
        breaker._record_failure(Exception("fail"))

        with patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True):
            result = await safe_request(
                "GET",
                "https://example.com",
                ssrf_protection=False,
                circuit_breaker=breaker,
            )
        assert isinstance(result, Err)

    @pytest.mark.asyncio
    async def test_bridge_http_retry_on_server_error(self) -> None:
        """Retries on 5xx status codes."""
        from taipanstack.bridges.http_bridge import safe_request

        response_500 = MagicMock()
        response_500.status_code = 500
        response_200 = MagicMock()
        response_200.status_code = 200

        call_count = 0

        async def fake_request(*a: object, **kw: object) -> MagicMock:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return response_500
            return response_200

        mock_client = AsyncMock()
        mock_client.request = fake_request
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with (
            patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
            patch("taipanstack.bridges.http_bridge.httpx") as mock_httpx,
        ):
            mock_httpx.AsyncClient.return_value = mock_client
            result = await safe_request(
                "GET",
                "https://example.com",
                ssrf_protection=False,
                retry_config=RetryConfig(
                    max_attempts=2, initial_delay=0.01, max_delay=0.02, jitter=False
                ),
            )
        assert isinstance(result, Ok)
        assert call_count == 2

    @pytest.mark.asyncio
    async def test_bridge_http_retry_on_connection_error(
        self,
    ) -> None:
        """Retries on connection errors."""
        from taipanstack.bridges.http_bridge import safe_request

        response_200 = MagicMock()
        response_200.status_code = 200

        call_count = 0

        async def fake_request(*a: object, **kw: object) -> MagicMock:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise ConnectionError("refused")
            return response_200

        mock_client = AsyncMock()
        mock_client.request = fake_request
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with (
            patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
            patch("taipanstack.bridges.http_bridge.httpx") as mock_httpx,
        ):
            mock_httpx.AsyncClient.return_value = mock_client
            result = await safe_request(
                "GET",
                "https://example.com",
                ssrf_protection=False,
                retry_config=RetryConfig(
                    max_attempts=2, initial_delay=0.01, max_delay=0.02, jitter=False
                ),
            )
        assert isinstance(result, Ok)

    @pytest.mark.asyncio
    async def test_bridge_http_all_retries_fail(self) -> None:
        """Returns Err when all retries are exhausted."""
        from taipanstack.bridges.http_bridge import safe_request

        mock_client = AsyncMock()
        mock_client.request = AsyncMock(side_effect=ConnectionError("fail"))
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with (
            patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
            patch("taipanstack.bridges.http_bridge.httpx") as mock_httpx,
        ):
            mock_httpx.AsyncClient.return_value = mock_client
            result = await safe_request(
                "GET",
                "https://example.com",
                ssrf_protection=False,
                retry_config=RetryConfig(
                    max_attempts=2, initial_delay=0.01, max_delay=0.02, jitter=False
                ),
            )
        assert isinstance(result, Err)

    @pytest.mark.asyncio
    async def test_bridge_http_zero_attempts_returns_runtime_error(
        self,
    ) -> None:
        """A zero-attempt retry config returns a runtime error wrapper."""
        from taipanstack.bridges.http_bridge import safe_request

        result = await safe_request(
            "GET",
            "https://example.com",
            ssrf_protection=False,
            retry_config=RetryConfig(max_attempts=0, jitter=False),
        )

        assert isinstance(result, Err)
        assert isinstance(result.err_value, RuntimeError)
        assert str(result.err_value) == "Request failed"

    @pytest.mark.asyncio
    async def test_bridge_http_circuit_breaker_records_failure_on_request_exception(
        self,
    ) -> None:
        """A closed circuit breaker records failures raised during the request."""
        from taipanstack.bridges.http_bridge import safe_request

        breaker = CircuitBreaker(name="record-http", failure_threshold=5)
        mock_client = AsyncMock()
        mock_client.request = AsyncMock(side_effect=ConnectionError("fail"))
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with (
            patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
            patch("taipanstack.bridges.http_bridge.httpx") as mock_httpx,
        ):
            mock_httpx.AsyncClient.return_value = mock_client
            result = await safe_request(
                "GET",
                "https://example.com",
                ssrf_protection=False,
                circuit_breaker=breaker,
            )

        assert isinstance(result, Err)
        assert breaker.failure_count == 1


class TestSafeHttpClient:
    """Tests for the SafeHttpClient async context manager."""

    @pytest.mark.asyncio
    async def test_bridge_http_client_timeout_default(self) -> None:
        """Verifies that SafeHttpClient uses a default timeout of 10.0."""
        from taipanstack.bridges.http_bridge import SafeHttpClient

        mock_client = AsyncMock()
        mock_client.aclose = AsyncMock()

        with (
            patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
            patch("taipanstack.bridges.http_bridge.httpx") as mock_httpx,
        ):
            mock_httpx.AsyncClient.return_value = mock_client

            async with SafeHttpClient(ssrf_protection=False):
                assert True

        mock_httpx.AsyncClient.assert_called_once_with(
            timeout=10.0, event_hooks={"response": [ANY]}
        )

    @pytest.mark.asyncio
    async def test_bridge_http_no_httpx_raises(self) -> None:
        """Entering the context raises ImportError without httpx."""
        from taipanstack.bridges.http_bridge import SafeHttpClient

        with patch("taipanstack.bridges.http_bridge._HAS_HTTPX", False):
            with pytest.raises(ImportError):
                async with SafeHttpClient():
                    assert True

    @pytest.mark.asyncio
    async def test_bridge_http_lifecycle_ok(self) -> None:
        """Client opens and closes properly."""
        from taipanstack.bridges.http_bridge import SafeHttpClient

        mock_client = AsyncMock()
        mock_client.aclose = AsyncMock()

        with (
            patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
            patch("taipanstack.bridges.http_bridge.httpx") as mock_httpx,
        ):
            mock_httpx.AsyncClient.return_value = mock_client

            async with SafeHttpClient(ssrf_protection=False) as client:
                assert client._client is not None

        mock_client.aclose.assert_called_once()

    @pytest.mark.asyncio
    async def test_bridge_http_request_without_context_returns_err(
        self,
    ) -> None:
        """Request without entering context returns Err."""
        from taipanstack.bridges.http_bridge import SafeHttpClient

        client = SafeHttpClient()
        result = await client.request("GET", "https://example.com")
        assert isinstance(result, Err)
        assert "not initialised" in str(result.err_value)

    @pytest.mark.asyncio
    async def test_bridge_http_get_post_put_delete_patch(
        self,
    ) -> None:
        """Convenience methods delegate to request."""
        from taipanstack.bridges.http_bridge import SafeHttpClient

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_client = AsyncMock()
        mock_client.request = AsyncMock(return_value=mock_response)
        mock_client.aclose = AsyncMock()

        with (
            patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
            patch("taipanstack.bridges.http_bridge.httpx") as mock_httpx,
        ):
            mock_httpx.AsyncClient.return_value = mock_client

            async with SafeHttpClient(ssrf_protection=False) as client:
                for method in ("get", "post", "put", "delete", "patch"):
                    result = await getattr(client, method)("https://example.com")
                    assert isinstance(result, Ok)

    @pytest.mark.asyncio
    async def test_bridge_http_ssrf_blocks_in_client(self) -> None:
        """SSRF protection blocks requests in the client."""
        from taipanstack.bridges.http_bridge import SafeHttpClient

        mock_client = AsyncMock()
        mock_client.aclose = AsyncMock()

        with (
            patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
            patch("taipanstack.bridges.http_bridge.httpx") as mock_httpx,
        ):
            mock_httpx.AsyncClient.return_value = mock_client

            async with SafeHttpClient(ssrf_protection=True) as client:
                result = await client.get("http://127.0.0.1/admin")
            assert isinstance(result, Err)

    @pytest.mark.asyncio
    async def test_bridge_http_client_ssrf_ok_path_calls_request(
        self,
    ) -> None:
        """SSRF-enabled client requests proceed when the guard returns Ok."""
        from taipanstack.bridges.http_bridge import SafeHttpClient

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_client = AsyncMock()
        mock_client.request = AsyncMock(return_value=mock_response)
        mock_client.aclose = AsyncMock()

        with (
            patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
            patch(
                "taipanstack.bridges.http_bridge.resolve_safe_ip",
                return_value=Ok(("https://example.com", "93.184.216.34")),
            ),
            patch("taipanstack.bridges.http_bridge.httpx") as mock_httpx,
        ):
            mock_httpx.AsyncClient.return_value = mock_client

            async with SafeHttpClient(ssrf_protection=True) as client:
                result = await client.get("https://example.com")

        assert isinstance(result, Ok)
        mock_client.request.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_bridge_http_client_retry_on_status(self) -> None:
        """Client retries on retryable status codes."""
        from taipanstack.bridges.http_bridge import SafeHttpClient

        response_503 = MagicMock()
        response_503.status_code = 503
        response_200 = MagicMock()
        response_200.status_code = 200

        call_count = 0

        async def fake_request(*a: object, **kw: object) -> MagicMock:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return response_503
            return response_200

        mock_client = AsyncMock()
        mock_client.request = fake_request
        mock_client.aclose = AsyncMock()

        with (
            patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
            patch("taipanstack.bridges.http_bridge.httpx") as mock_httpx,
        ):
            mock_httpx.AsyncClient.return_value = mock_client

            async with SafeHttpClient(
                ssrf_protection=False,
                retry_config=RetryConfig(
                    max_attempts=2, initial_delay=0.01, max_delay=0.02, jitter=False
                ),
            ) as client:
                result = await client.get("https://example.com")

        assert isinstance(result, Ok)

    @pytest.mark.asyncio
    async def test_bridge_http_client_retry_on_exception(
        self,
    ) -> None:
        """Client retries on connection exceptions."""
        from taipanstack.bridges.http_bridge import SafeHttpClient

        response_200 = MagicMock()
        response_200.status_code = 200

        call_count = 0

        async def fake_request(*a: object, **kw: object) -> MagicMock:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise ConnectionError("refused")
            return response_200

        mock_client = AsyncMock()
        mock_client.request = fake_request
        mock_client.aclose = AsyncMock()

        with (
            patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
            patch("taipanstack.bridges.http_bridge.httpx") as mock_httpx,
        ):
            mock_httpx.AsyncClient.return_value = mock_client

            async with SafeHttpClient(
                ssrf_protection=False,
                retry_config=RetryConfig(
                    max_attempts=2, initial_delay=0.01, max_delay=0.02, jitter=False
                ),
            ) as client:
                result = await client.get("https://example.com")

        assert isinstance(result, Ok)

    @pytest.mark.asyncio
    async def test_bridge_http_client_breaker_integration(
        self,
    ) -> None:
        """Client respects circuit breaker state."""
        from taipanstack.bridges.http_bridge import SafeHttpClient

        breaker = CircuitBreaker(name="http", failure_threshold=1)
        breaker._record_failure(Exception("trip"))

        mock_client = AsyncMock()
        mock_client.aclose = AsyncMock()

        with (
            patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
            patch("taipanstack.bridges.http_bridge.httpx") as mock_httpx,
        ):
            mock_httpx.AsyncClient.return_value = mock_client

            async with SafeHttpClient(
                ssrf_protection=False,
                circuit_breaker=breaker,
            ) as client:
                result = await client.get("https://example.com")

        assert isinstance(result, Err)

    @pytest.mark.asyncio
    async def test_bridge_http_client_all_retries_fail(self) -> None:
        """Client returns Err when all retries exhausted."""
        from taipanstack.bridges.http_bridge import SafeHttpClient

        mock_client = AsyncMock()
        mock_client.request = AsyncMock(side_effect=ConnectionError("fail"))
        mock_client.aclose = AsyncMock()

        breaker = CircuitBreaker(name="http_fail", failure_threshold=10)

        with (
            patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
            patch("taipanstack.bridges.http_bridge.httpx") as mock_httpx,
        ):
            mock_httpx.AsyncClient.return_value = mock_client

            async with SafeHttpClient(
                ssrf_protection=False,
                retry_config=RetryConfig(
                    max_attempts=2, initial_delay=0.01, max_delay=0.02, jitter=False
                ),
                circuit_breaker=breaker,
            ) as client:
                result = await client.get("https://example.com")

        assert isinstance(result, Err)

    @pytest.mark.asyncio
    async def test_bridge_http_client_zero_attempts_returns_runtime_error(
        self,
    ) -> None:
        """Client returns a runtime error wrapper when retries are disabled."""
        from taipanstack.bridges.http_bridge import SafeHttpClient

        mock_client = AsyncMock()
        mock_client.aclose = AsyncMock()

        with (
            patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
            patch("taipanstack.bridges.http_bridge.httpx") as mock_httpx,
        ):
            mock_httpx.AsyncClient.return_value = mock_client

            async with SafeHttpClient(
                ssrf_protection=False,
                retry_config=RetryConfig(max_attempts=0, jitter=False),
            ) as client:
                result = await client.get("https://example.com")

        assert isinstance(result, Err)
        assert isinstance(result.err_value, RuntimeError)
        assert str(result.err_value) == "Request failed"

    @pytest.mark.asyncio
    async def test_bridge_http_aexit_without_client_is_noop(
        self,
    ) -> None:
        """Exiting without an initialised client is a no-op."""
        from taipanstack.bridges.http_bridge import SafeHttpClient

        client = SafeHttpClient()

        await client.__aexit__(None, None, None)

        assert client._client is None


def test_bridge_http_http_bridge_import_error_coverage() -> None:
    """Test http_bridge import error fallback branches."""
    import importlib
    import sys

    original_httpx = sys.modules.pop("httpx", None)
    sys.modules["httpx"] = None  # type: ignore
    try:
        import taipanstack.bridges.http_bridge as http_mod

        importlib.reload(http_mod)
        assert http_mod._HAS_HTTPX is False
    finally:
        if original_httpx is not None:
            sys.modules["httpx"] = original_httpx
        else:
            sys.modules.pop("httpx", None)
        importlib.reload(http_mod)


def test_bridge_http_import_error_coverage():
    import importlib
    import sys

    sys.modules.get("taipanstack.bridges.http_bridge")
    original_httpx = sys.modules.pop("httpx", None)

    try:
        sys.modules["httpx"] = None

        from taipanstack.bridges import http_bridge

        importlib.reload(http_bridge)

        assert http_bridge._HAS_HTTPX is False
    finally:
        if original_httpx is not None:
            sys.modules["httpx"] = original_httpx
        else:
            sys.modules.pop("httpx", None)

        importlib.reload(http_bridge)


def test_bridge_http_success_coverage():
    import importlib
    import sys
    from unittest.mock import MagicMock

    sys.modules.get("taipanstack.bridges.http_bridge")
    original_httpx = sys.modules.pop("httpx", None)

    try:
        sys.modules["httpx"] = MagicMock()

        from taipanstack.bridges import http_bridge

        importlib.reload(http_bridge)

        assert http_bridge._HAS_HTTPX is True
    finally:
        if original_httpx is not None:
            sys.modules["httpx"] = original_httpx
        else:
            sys.modules.pop("httpx", None)

        importlib.reload(http_bridge)


class TestSsrfRedirectGuard:
    """Redirect targets are revalidated with guard_ssrf (real httpx)."""

    _PUBLIC_HOST = "http://93.184.216.34"
    _PRIVATE_URL = "http://169.254.169.254/latest/meta-data"

    def _handler(self, seen: list[str]):
        """MockTransport handler routing by path and recording each hop."""

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url))
            if request.url.path == "/start":
                return httpx.Response(
                    302,
                    headers={"location": self._PRIVATE_URL},
                    request=request,
                )
            if request.url.path == "/public":
                return httpx.Response(
                    302,
                    headers={"location": "http://1.1.1.1/final"},
                    request=request,
                )
            if request.url.path == "/relative":
                return httpx.Response(
                    302, headers={"location": "/final"}, request=request
                )
            if request.url.path == "/no-location":
                return httpx.Response(302, request=request)
            return httpx.Response(200, text="ok", request=request)

        return handler

    def _patched_client(self, handler):
        """Patch AsyncClient so the bridge builds a real client on MockTransport."""
        real_client_cls = httpx.AsyncClient

        def _factory(**kwargs: object) -> httpx.AsyncClient:
            return real_client_cls(transport=httpx.MockTransport(handler), **kwargs)

        return patch("taipanstack.bridges.http_bridge.httpx.AsyncClient", new=_factory)

    @pytest.mark.asyncio
    async def test_redirect_to_private_ip_blocked(self) -> None:
        """302 to a link-local IP is blocked and never requested."""
        from taipanstack.bridges.http_bridge import safe_request

        seen: list[str] = []
        with self._patched_client(self._handler(seen)):
            result = await safe_request(
                "GET", f"{self._PUBLIC_HOST}/start", follow_redirects=True
            )

        assert isinstance(result, Err)
        assert isinstance(result.err_value, SecurityError)
        assert seen == [f"{self._PUBLIC_HOST}/start"]

    @pytest.mark.asyncio
    async def test_redirect_to_public_url_allowed(self) -> None:
        """302 to a public URL is followed."""
        from taipanstack.bridges.http_bridge import safe_request

        seen: list[str] = []
        with self._patched_client(self._handler(seen)):
            result = await safe_request(
                "GET", f"{self._PUBLIC_HOST}/public", follow_redirects=True
            )

        assert isinstance(result, Ok)
        assert result.ok_value.status_code == 200
        assert seen == [f"{self._PUBLIC_HOST}/public", "http://1.1.1.1/final"]

    @pytest.mark.asyncio
    async def test_relative_redirect_allowed(self) -> None:
        """Relative 302 resolves against the request URL and is followed."""
        from taipanstack.bridges.http_bridge import safe_request

        seen: list[str] = []
        with self._patched_client(self._handler(seen)):
            result = await safe_request(
                "GET", f"{self._PUBLIC_HOST}/relative", follow_redirects=True
            )

        assert isinstance(result, Ok)
        assert result.ok_value.status_code == 200
        assert seen == [f"{self._PUBLIC_HOST}/relative", f"{self._PUBLIC_HOST}/final"]

    @pytest.mark.asyncio
    async def test_redirect_blocked_when_follow_redirects_via_kwargs(
        self,
    ) -> None:
        """Blocked redirect when follow_redirects comes via request kwargs."""
        from taipanstack.bridges.http_bridge import SafeHttpClient

        seen: list[str] = []
        with self._patched_client(self._handler(seen)):
            async with SafeHttpClient() as client:
                result = await client.get(
                    f"{self._PUBLIC_HOST}/start", follow_redirects=True
                )

        assert isinstance(result, Err)
        assert isinstance(result.err_value, SecurityError)
        assert seen == [f"{self._PUBLIC_HOST}/start"]

    @pytest.mark.asyncio
    async def test_redirect_not_validated_when_follow_redirects_false(
        self,
    ) -> None:
        """With follow_redirects=False the 302 is returned untouched."""
        from taipanstack.bridges.http_bridge import safe_request

        seen: list[str] = []
        with self._patched_client(self._handler(seen)):
            result = await safe_request("GET", f"{self._PUBLIC_HOST}/start")

        assert isinstance(result, Ok)
        assert result.ok_value.status_code == 302
        assert seen == [f"{self._PUBLIC_HOST}/start"]

    @pytest.mark.asyncio
    async def test_redirect_without_location_header_ignored(self) -> None:
        """302 without Location header is not treated as a redirect target."""
        from taipanstack.bridges.http_bridge import safe_request

        seen: list[str] = []
        with self._patched_client(self._handler(seen)):
            result = await safe_request(
                "GET", f"{self._PUBLIC_HOST}/no-location", follow_redirects=True
            )

        assert isinstance(result, Ok)
        assert result.ok_value.status_code == 302
        assert seen == [f"{self._PUBLIC_HOST}/no-location"]

    @pytest.mark.asyncio
    async def test_concurrent_requests_isolate_follow_redirects(self) -> None:
        """Concurrent tasks on one SafeHttpClient do not race on follow_redirects."""
        import asyncio

        from taipanstack.bridges.http_bridge import SafeHttpClient

        seen: list[str] = []
        with self._patched_client(self._handler(seen)):
            async with SafeHttpClient() as client:
                res_follow, res_no_follow = await asyncio.gather(
                    client.get(f"{self._PUBLIC_HOST}/start", follow_redirects=True),
                    client.get(f"{self._PUBLIC_HOST}/start", follow_redirects=False),
                )

        assert isinstance(res_follow, Err)
        assert isinstance(res_follow.err_value, SecurityError)
        assert isinstance(res_no_follow, Ok)
        assert res_no_follow.ok_value.status_code == 302
        assert seen == [f"{self._PUBLIC_HOST}/start", f"{self._PUBLIC_HOST}/start"]

    @pytest.mark.asyncio
    async def test_ssrf_redirect_error_fails_fast_without_retry_or_cb_poisoning(
        self,
    ) -> None:
        """SecurityError from a blocked redirect is not retried or counted by CB."""
        from taipanstack.bridges.http_bridge import safe_request

        seen: list[str] = []
        cb = CircuitBreaker(name="ssrf-redirect-cb", failure_threshold=2)
        retry = RetryConfig(max_attempts=3, initial_delay=0.0)
        with self._patched_client(self._handler(seen)):
            result = await safe_request(
                "GET",
                f"{self._PUBLIC_HOST}/start",
                follow_redirects=True,
                retry_config=retry,
                circuit_breaker=cb,
            )

        assert isinstance(result, Err)
        assert isinstance(result.err_value, SecurityError)
        assert seen == [f"{self._PUBLIC_HOST}/start"]
        assert cb.failure_count == 0

    @pytest.mark.asyncio
    async def test_safe_http_client_does_not_mutate_caller_event_hooks(self) -> None:
        """Re-entering SafeHttpClient does not mutate caller hooks or duplicate ours."""
        from taipanstack.bridges.http_bridge import SafeHttpClient

        caller_calls: list[int] = []

        async def _caller_hook(response: httpx.Response) -> None:
            caller_calls.append(response.status_code)

        caller_response_hooks = [_caller_hook]
        seen: list[str] = []
        with self._patched_client(self._handler(seen)):
            client = SafeHttpClient(
                event_hooks={"response": caller_response_hooks},
            )
            async with client:
                res1 = await client.get(f"{self._PUBLIC_HOST}/final")
            async with client:
                res2 = await client.get(f"{self._PUBLIC_HOST}/final")

        assert isinstance(res1, Ok)
        assert isinstance(res2, Ok)
        assert caller_response_hooks == [_caller_hook]
        assert caller_calls == [200, 200]


class TestHttpBridgeRegressions:
    """Targeted regression tests for base_url SSRF resolution and CB recovery."""

    @pytest.mark.asyncio
    async def test_safe_http_client_resolves_base_url_for_ssrf_public_ok(self) -> None:
        """Relative URL with public base_url resolves before SSRF check."""
        from taipanstack.bridges.http_bridge import SafeHttpClient

        transport = httpx.MockTransport(lambda _request: httpx.Response(200, text="ok"))
        with patch(
            "taipanstack.bridges.http_bridge.resolve_safe_ip",
            return_value=Ok(("https://api.example.com/v1/items", "93.184.216.34")),
        ) as mock_guard:
            async with SafeHttpClient(
                base_url="https://api.example.com",
                mounts={"all://": transport},
            ) as client:
                result = await client.get("/v1/items")

        assert isinstance(result, Ok)
        assert result.ok_value.status_code == 200
        mock_guard.assert_called_once_with("https://api.example.com/v1/items")

    @pytest.mark.asyncio
    async def test_safe_http_client_resolves_private_base_url_blocked_by_ssrf(
        self,
    ) -> None:
        """Relative URL with private base_url is blocked by SSRF protection."""
        from taipanstack.bridges.http_bridge import SafeHttpClient

        transport = httpx.MockTransport(
            lambda _request: httpx.Response(200, text="should-not-run")
        )
        async with SafeHttpClient(
            base_url="http://127.0.0.1:8080",
            mounts={"all://": transport},
        ) as client:
            result = await client.get("/admin")

        assert isinstance(result, Err)
        assert isinstance(result.err_value, SecurityError)

    @pytest.mark.asyncio
    async def test_http_circuit_breaker_records_success_and_closes_half_open(
        self,
    ) -> None:
        """Successful HTTP request records success and closes HALF_OPEN breaker."""
        from taipanstack.bridges.http_bridge import safe_request
        from taipanstack.resilience.circuit_breaker import CircuitState

        cb = CircuitBreaker(
            name="http-recover",
            failure_threshold=1,
            success_threshold=1,
            timeout=0.0,
        )
        cb._record_failure(ConnectionError("down"))
        assert cb.state is CircuitState.OPEN

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_client = AsyncMock()
        mock_client.request = AsyncMock(return_value=mock_response)
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with (
            patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
            patch("taipanstack.bridges.http_bridge.httpx") as mock_httpx,
        ):
            mock_httpx.AsyncClient.return_value = mock_client
            result = await safe_request(
                "GET",
                "https://example.com",
                ssrf_protection=False,
                circuit_breaker=cb,
            )

        assert isinstance(result, Ok)
        assert cb.state is CircuitState.CLOSED

    @pytest.mark.asyncio
    async def test_http_503_final_attempt_records_failure_not_close_half_open(
        self,
    ) -> None:
        """503 on final attempt records breaker failure and does not close HALF_OPEN."""
        from taipanstack.bridges.http_bridge import safe_request
        from taipanstack.resilience.circuit_breaker import CircuitState

        cb = CircuitBreaker(
            name="http-503-half-open",
            failure_threshold=1,
            success_threshold=1,
            timeout=0.0,
        )
        cb._record_failure(ConnectionError("down"))
        assert cb.state is CircuitState.OPEN

        mock_response = MagicMock()
        mock_response.status_code = 503
        mock_client = AsyncMock()
        mock_client.request = AsyncMock(return_value=mock_response)
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with (
            patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
            patch("taipanstack.bridges.http_bridge.httpx") as mock_httpx,
        ):
            mock_httpx.AsyncClient.return_value = mock_client
            result = await safe_request(
                "GET",
                "https://example.com",
                ssrf_protection=False,
                circuit_breaker=cb,
                retry_config=RetryConfig(
                    max_attempts=2, initial_delay=0.0, max_delay=0.0, jitter=False
                ),
            )

        assert isinstance(result, Ok)
        assert result.ok_value.status_code == 503
        assert cb.state is CircuitState.OPEN
        assert cb.failure_count >= 1

    @pytest.mark.asyncio
    async def test_http_retry_aborts_when_circuit_breaker_opens(self) -> None:
        """Retry loop stops immediately once circuit breaker opens on attempt 1."""
        from taipanstack.bridges.http_bridge import safe_request
        from taipanstack.resilience.circuit_breaker import CircuitBreakerError

        cb = CircuitBreaker(
            name="http-trip-mid-retry", failure_threshold=1, timeout=60.0
        )
        calls = 0

        async def fail_request(*args: object, **kwargs: object) -> MagicMock:
            nonlocal calls
            calls += 1
            raise ConnectionError("down")

        mock_client = AsyncMock()
        mock_client.request = fail_request
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with (
            patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
            patch("taipanstack.bridges.http_bridge.httpx") as mock_httpx,
        ):
            mock_httpx.AsyncClient.return_value = mock_client
            result = await safe_request(
                "GET",
                "https://example.com",
                ssrf_protection=False,
                circuit_breaker=cb,
                retry_config=RetryConfig(
                    max_attempts=3, initial_delay=0.0, max_delay=0.0, jitter=False
                ),
            )

        assert isinstance(result, Err)
        assert isinstance(result.err_value, CircuitBreakerError)
        assert calls == 1

    @pytest.mark.asyncio
    async def test_http_retry_status_503_trips_circuit_breaker_mid_retry(self) -> None:
        """Retryable HTTP 503 records failure on attempt 1 and aborts attempt 2."""
        from taipanstack.bridges.http_bridge import safe_request
        from taipanstack.resilience.circuit_breaker import CircuitBreakerError

        cb = CircuitBreaker(
            name="http-503-trip-mid-retry", failure_threshold=1, timeout=60.0
        )
        calls = 0

        async def status_503(*args: object, **kwargs: object) -> MagicMock:
            nonlocal calls
            calls += 1
            resp = MagicMock()
            resp.status_code = 503
            return resp

        mock_client = AsyncMock()
        mock_client.request = status_503
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with (
            patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
            patch("taipanstack.bridges.http_bridge.httpx") as mock_httpx,
        ):
            mock_httpx.AsyncClient.return_value = mock_client
            result = await safe_request(
                "GET",
                "https://example.com",
                ssrf_protection=False,
                circuit_breaker=cb,
                retry_config=RetryConfig(
                    max_attempts=3, initial_delay=0.0, max_delay=0.0, jitter=False
                ),
            )

        assert isinstance(result, Err)
        assert isinstance(result.err_value, CircuitBreakerError)
        assert calls == 1

    @pytest.mark.asyncio
    async def test_http_retry_allows_half_open_probe_after_cooldown(self) -> None:
        """When CB timeout elapses before retry, attempt 2 probes in HALF_OPEN."""
        from taipanstack.bridges.http_bridge import safe_request
        from taipanstack.resilience.circuit_breaker import CircuitState

        cb = CircuitBreaker(
            name="http-half-open-retry",
            failure_threshold=1,
            success_threshold=1,
            timeout=0.0,
        )
        calls = 0

        async def flaky_request(*args: object, **kwargs: object) -> MagicMock:
            nonlocal calls
            calls += 1
            resp = MagicMock()
            resp.status_code = 503 if calls == 1 else 200
            return resp

        mock_client = AsyncMock()
        mock_client.request = flaky_request
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with (
            patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
            patch("taipanstack.bridges.http_bridge.httpx") as mock_httpx,
        ):
            mock_httpx.AsyncClient.return_value = mock_client
            result = await safe_request(
                "GET",
                "https://example.com",
                ssrf_protection=False,
                circuit_breaker=cb,
                retry_config=RetryConfig(
                    max_attempts=2, initial_delay=0.0, max_delay=0.0, jitter=False
                ),
            )

        assert isinstance(result, Ok)
        assert result.ok_value.status_code == 200
        assert calls == 2
        assert cb.state is CircuitState.CLOSED


class TestHttpBridgeDnsPinning:
    """Tests for SSRF DNS pinning and Host/SNI preservation."""

    @pytest.mark.asyncio
    async def test_pin_url_to_ip_ipv4_https_sets_host_and_sni(self) -> None:
        from taipanstack.bridges.http_bridge import _pin_url_to_ip

        url, kw = _pin_url_to_ip(
            "https://user:pass@api.example.com:8443/v1?x=1#top",
            "93.184.216.34",
            {},
        )
        assert url == "https://user:pass@93.184.216.34:8443/v1?x=1#top"
        assert kw["headers"] == {"Host": "api.example.com:8443"}
        assert kw["extensions"] == {"sni_hostname": b"api.example.com"}

    @pytest.mark.asyncio
    async def test_pin_url_to_ip_ipv6_and_user_only_auth_and_existing_host(
        self,
    ) -> None:
        from taipanstack.bridges.http_bridge import _pin_url_to_ip

        url, kw = _pin_url_to_ip(
            "http://user@example.com/path",
            "2606:2800:220:1:248:1893:25c8:1946",
            {"headers": {"host": "custom.host"}},
        )
        assert url == "http://user@[2606:2800:220:1:248:1893:25c8:1946]/path"
        assert kw["headers"] == {"host": "custom.host"}
        assert "extensions" not in kw

    @pytest.mark.asyncio
    async def test_pin_url_to_ip_literal_ip_or_empty_host_passthrough(self) -> None:
        from taipanstack.bridges.http_bridge import _pin_url_to_ip

        url1, kw1 = _pin_url_to_ip("http://93.184.216.34/a", "93.184.216.34", {})
        assert url1 == "http://93.184.216.34/a"
        assert kw1 == {}

        url2, kw2 = _pin_url_to_ip("/relative", "93.184.216.34", {})
        assert url2 == "/relative"
        assert kw2 == {}

    @pytest.mark.asyncio
    async def test_pin_url_to_ip_idn_hostname_encodes_punycode(self) -> None:
        from taipanstack.bridges.http_bridge import _pin_url_to_ip

        url, kw = _pin_url_to_ip(
            "https://münchen.de/api",
            "93.184.216.34",
            {},
        )
        assert url == "https://93.184.216.34/api"
        assert kw["headers"] == {"Host": "münchen.de"}
        assert kw["extensions"] == {"sni_hostname": b"xn--mnchen-3ya.de"}

    @pytest.mark.asyncio
    async def test_pin_url_to_ip_respects_client_level_host_header(self) -> None:
        from taipanstack.bridges.http_bridge import SafeHttpClient

        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(200, text="ok", request=request)

        with patch(
            "taipanstack.bridges.http_bridge.resolve_safe_ip",
            return_value=Ok(("https://api.example.com/v1", "93.184.216.34")),
        ):
            async with SafeHttpClient(
                headers={"Host": "vhost.internal"},
                mounts={"all://": httpx.MockTransport(handler)},
            ) as client:
                result = await client.get("https://api.example.com/v1")

        assert isinstance(result, Ok)
        assert len(captured) == 1
        assert str(captured[0].url) == "https://93.184.216.34/v1"
        assert captured[0].headers["host"] == "vhost.internal"
        assert captured[0].extensions["sni_hostname"] == b"api.example.com"

    @pytest.mark.asyncio
    async def test_safe_request_real_mock_transport_receives_pinned_ip_host_and_sni(
        self,
    ) -> None:
        from taipanstack.bridges.http_bridge import safe_request

        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(200, text="ok", request=request)

        real_client_cls = httpx.AsyncClient

        def _factory(**kwargs: object) -> httpx.AsyncClient:
            return real_client_cls(transport=httpx.MockTransport(handler), **kwargs)

        with (
            patch(
                "taipanstack.bridges.http_bridge.resolve_safe_ip",
                return_value=Ok(("https://api.example.com/v1", "93.184.216.34")),
            ),
            patch("taipanstack.bridges.http_bridge.httpx.AsyncClient", new=_factory),
        ):
            result = await safe_request("GET", "https://api.example.com/v1")

        assert isinstance(result, Ok)
        assert len(captured) == 1
        assert str(captured[0].url) == "https://93.184.216.34/v1"
        assert captured[0].headers["host"] == "api.example.com"
        assert captured[0].extensions["sni_hostname"] == b"api.example.com"


@pytest.mark.asyncio
async def test_bridge_http_safe_http_client_reentry_closes_prior_client() -> None:
    """Re-entering SafeHttpClient.__aenter__ must close the prior AsyncClient."""
    from taipanstack.bridges.http_bridge import SafeHttpClient

    first_client = MagicMock()
    first_client.aclose = AsyncMock()
    second_client = MagicMock()
    second_client.aclose = AsyncMock()

    with (
        patch("taipanstack.bridges.http_bridge._HAS_HTTPX", True),
        patch(
            "taipanstack.bridges.http_bridge.httpx.AsyncClient",
            side_effect=[first_client, second_client],
        ),
    ):
        client = SafeHttpClient()
        await client.__aenter__()
        await client.__aenter__()
        first_client.aclose.assert_awaited_once()
        await client.__aexit__(None, None, None)
        second_client.aclose.assert_awaited_once()
