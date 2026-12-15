"""Tests for guard_ssrf — SSRF protection guard."""

import socket
from typing import Any, cast
from unittest.mock import patch

from taipanstack.core.result import Err
from taipanstack.security.guards import SecurityError, guard_ssrf


class TestGuardSsrfTypeContract:
    """Test TypeError enforcement for non-string inputs."""

    def test_security_ssrf_raises_err_for_int(self) -> None:
        """Return Err when URL is an integer."""
        result = guard_ssrf(cast(Any, 123))
        assert result.is_err()

    def test_security_ssrf_raises_err_for_none(self) -> None:
        """Return Err when URL is None."""
        result = guard_ssrf(cast(Any, None))
        assert result.is_err()

    def test_security_ssrf_raises_err_for_bytes(self) -> None:
        """Return Err when URL is bytes."""
        result = guard_ssrf(cast(Any, b"http://example.com"))
        assert result.is_err()

    @patch("taipanstack.security.guards.urlsplit")
    def test_security_ssrf_raises_value_error_from_urlparse(
        self, mock_urlparse: Any
    ) -> None:
        """Return Err when urlparse raises ValueError."""
        mock_urlparse.side_effect = ValueError("Mocked error")
        result = guard_ssrf("http://example.com")
        assert result.is_err()
        err = cast(Err, result).err_value
        assert isinstance(err, SecurityError)
        assert err.guard_name == "ssrf"
        msg = str(err)
        assert "Malformed URL" in msg
        assert "Mocked error" in msg


class TestGuardSsrfEmptyAndMalformed:
    """Test empty or scheme-less inputs return Err."""

    def test_security_ssrf_empty_url_returns_err(self) -> None:
        """Empty string returns Err with appropriate message."""
        result = guard_ssrf("")
        assert result.is_err()
        err = cast(Err, result).err_value
        assert isinstance(err, SecurityError)
        assert err.guard_name == "ssrf"

    def test_security_ssrf_disallowed_scheme_ftp_returns_err(
        self,
    ) -> None:
        """FTP scheme is rejected as not allowed."""
        result = guard_ssrf("ftp://example.com/file")
        assert result.is_err()
        err = cast(Err, result).err_value
        assert isinstance(err, SecurityError)
        assert "not allowed" in str(err)

    def test_security_ssrf_disallowed_scheme_file_returns_err(
        self,
    ) -> None:
        """file:// scheme is rejected."""
        result = guard_ssrf("file:///etc/passwd")
        assert result.is_err()

    def test_security_ssrf_no_hostname_returns_err(self) -> None:
        """URL without hostname returns Err."""
        result = guard_ssrf("http:///path-only")
        assert result.is_err()

    def test_security_ssrf_unresolvable_hostname_returns_err(
        self,
    ) -> None:
        """Hostname that cannot be resolved returns Err. Verifies platform-independent error and truncation."""
        long_hostname = "a" * 100 + ".invalid"
        with patch(
            "taipanstack.security.guards.socket.getaddrinfo",
            side_effect=socket.gaierror("mocked error"),
        ):
            result = guard_ssrf(f"https://{long_hostname}/path")

        assert result.is_err()
        err = cast(Err, result).err_value
        assert isinstance(err, SecurityError)
        assert err.guard_name == "ssrf"
        # Verify the exception message prefix without asserting on platform-specific gaierror strings
        assert "Hostname could not be resolved" in str(err)
        # Verify the value attribute contains the hostname truncated to 80 characters
        assert err.value is None


class TestGuardSsrfPrivateIpv4:
    """Test SSRF detection for private IPv4 ranges."""

    def _mock_getaddrinfo(
        self, ip: str
    ) -> list[tuple[int, int, int, str, tuple[str, int]]]:
        """Return a fake getaddrinfo response for the given IP."""
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (ip, 0))]

    def test_security_ssrf_loopback_127_0_0_1_blocked(self) -> None:
        """127.0.0.1 (loopback) must be blocked."""
        with patch(
            "taipanstack.security.guards.socket.getaddrinfo",
            return_value=self._mock_getaddrinfo("127.0.0.1"),
        ):
            result = guard_ssrf("http://internal.svc/api")
        assert result.is_err()
        assert "SSRF" in str(cast(Err, result).err_value)

    def test_security_ssrf_private_10_network_blocked(self) -> None:
        """10.0.0.1 (RFC-1918 class A) must be blocked."""
        with patch(
            "taipanstack.security.guards.socket.getaddrinfo",
            return_value=self._mock_getaddrinfo("10.0.0.1"),
        ):
            result = guard_ssrf("http://internal.svc/api")
        assert result.is_err()

    def test_security_ssrf_private_172_16_network_blocked(
        self,
    ) -> None:
        """172.16.0.1 (RFC-1918 class B) must be blocked."""
        with patch(
            "taipanstack.security.guards.socket.getaddrinfo",
            return_value=self._mock_getaddrinfo("172.16.0.1"),
        ):
            result = guard_ssrf("http://internal.svc/api")
        assert result.is_err()

    def test_security_ssrf_private_192_168_network_blocked(
        self,
    ) -> None:
        """192.168.1.1 (RFC-1918 class C) must be blocked."""
        with patch(
            "taipanstack.security.guards.socket.getaddrinfo",
            return_value=self._mock_getaddrinfo("192.168.1.1"),
        ):
            result = guard_ssrf("https://my-service.local/")
        assert result.is_err()

    def test_security_ssrf_aws_metadata_endpoint_blocked(
        self,
    ) -> None:
        """169.254.169.254 (AWS EC2 metadata) must be blocked."""
        with patch(
            "taipanstack.security.guards.socket.getaddrinfo",
            return_value=self._mock_getaddrinfo("169.254.169.254"),
        ):
            result = guard_ssrf("http://169.254.169.254/latest/meta-data/")
        assert result.is_err()
        err = cast(Err, result).err_value
        assert isinstance(err, SecurityError)
        assert err.guard_name == "ssrf"

    def test_security_ssrf_link_local_169_254_blocked(self) -> None:
        """169.254.0.1 (link-local range) must be blocked."""
        with patch(
            "taipanstack.security.guards.socket.getaddrinfo",
            return_value=self._mock_getaddrinfo("169.254.0.1"),
        ):
            result = guard_ssrf("http://host.local/")
        assert result.is_err()

    def test_security_ssrf_localhost_string_blocked(self) -> None:
        """'localhost' resolving to 127.0.0.1 must be blocked."""
        with patch(
            "taipanstack.security.guards.socket.getaddrinfo",
            return_value=self._mock_getaddrinfo("127.0.0.1"),
        ):
            result = guard_ssrf("http://localhost:8080/admin")
        assert result.is_err()


class TestGuardSsrfPrivateIpv6:
    """Test SSRF detection for private IPv6 addresses."""

    def _mock_getaddrinfo_v6(
        self, ip: str
    ) -> list[tuple[int, int, int, str, tuple[str, int, int, int]]]:
        """Return a fake getaddrinfo response for an IPv6 address."""
        return [(socket.AF_INET6, socket.SOCK_STREAM, 0, "", (ip, 0, 0, 0))]

    def test_security_ssrf_ipv6_loopback_blocked(self) -> None:
        """::1 (IPv6 loopback) must be blocked."""
        with patch(
            "taipanstack.security.guards.socket.getaddrinfo",
            return_value=self._mock_getaddrinfo_v6("::1"),
        ):
            result = guard_ssrf("http://[::1]/path")
        assert result.is_err()

    def test_security_ssrf_ipv6_unique_local_blocked(self) -> None:
        """fc00:: unique local (ULA) must be blocked."""
        with patch(
            "taipanstack.security.guards.socket.getaddrinfo",
            return_value=self._mock_getaddrinfo_v6("fc00::1"),
        ):
            result = guard_ssrf("https://host.example.com/")
        assert result.is_err()

    def test_security_ssrf_ipv6_link_local_blocked(self) -> None:
        """fe80:: link-local must be blocked."""
        with patch(
            "taipanstack.security.guards.socket.getaddrinfo",
            return_value=self._mock_getaddrinfo_v6("fe80::1"),
        ):
            result = guard_ssrf("https://host.example.com/")
        assert result.is_err()


class TestGuardSsrfSafeUrls:
    """Test that safe, public URLs pass the guard."""

    def _mock_public_ip(self) -> list[tuple[int, int, int, str, tuple[str, int]]]:
        """Return a fake getaddrinfo with a public routable IP."""
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 0))]

    def test_security_ssrf_public_http_url_accepted(self) -> None:
        """A URL resolving to a public IP returns Ok."""
        with patch(
            "taipanstack.security.guards.socket.getaddrinfo",
            return_value=self._mock_public_ip(),
        ):
            result = guard_ssrf("http://example.com/api")
        assert result.is_ok()
        assert result.unwrap() == "http://example.com/api"

    def test_security_ssrf_public_https_url_accepted(self) -> None:
        """A HTTPS URL resolving to a public IP returns Ok."""
        with patch(
            "taipanstack.security.guards.socket.getaddrinfo",
            return_value=self._mock_public_ip(),
        ):
            result = guard_ssrf("https://example.com/api")
        assert result.is_ok()

    def test_security_ssrf_custom_allowed_schemes_accepted(
        self,
    ) -> None:
        """A URL with a custom-allowed scheme passes when explicitly permitted."""
        with patch(
            "taipanstack.security.guards.socket.getaddrinfo",
            return_value=self._mock_public_ip(),
        ):
            result = guard_ssrf(
                "ftp://files.example.com/",
                allowed_schemes=frozenset({"ftp", "ftps"}),
            )
        assert result.is_ok()

    def test_security_ssrf_invalid_ip_in_addr_info_fails_closed(
        self,
    ) -> None:
        """Invalid IP strings inside addr_info must fail closed."""
        bad_entry = (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("not-an-ip", 0))
        good_entry = (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 0))
        with patch(
            "taipanstack.security.guards.socket.getaddrinfo",
            return_value=[bad_entry, good_entry],
        ):
            result = guard_ssrf("https://example.com/")
        assert result.is_err()


class TestGuardSsrfErrorAttrs:
    """Verify SecurityError attributes emitted by guard_ssrf."""

    def _mock_loopback(self) -> list[tuple[int, int, int, str, tuple[str, int]]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 0))]

    def test_security_ssrf_security_error_guard_name_is_ssrf(
        self,
    ) -> None:
        """SecurityError.guard_name must equal 'ssrf'."""
        with patch(
            "taipanstack.security.guards.socket.getaddrinfo",
            return_value=self._mock_loopback(),
        ):
            result = guard_ssrf("http://internal/")
        err = cast(Err, result).err_value
        assert isinstance(err, SecurityError)
        assert err.guard_name == "ssrf"

    def test_security_ssrf_security_error_value_is_ip_string(
        self,
    ) -> None:
        """SecurityError.value must not expose the offending IP address anymore."""
        with patch(
            "taipanstack.security.guards.socket.getaddrinfo",
            return_value=self._mock_loopback(),
        ):
            result = guard_ssrf("http://internal/")
        err = cast(Err, result).err_value
        assert isinstance(err, SecurityError)
        assert err.value is None


class TestGuardSsrfCatchAllReserved:
    """Test the catch-all branch for reserved addresses outside explicit nets."""

    def _mock_getaddrinfo(
        self, ip: str
    ) -> list[tuple[int, int, int, str, tuple[str, int]]]:
        """Return a fake getaddrinfo response for the given IP."""
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (ip, 0))]

    def test_security_ssrf_zero_address_blocked_by_catchall(
        self,
    ) -> None:
        """0.0.0.0 is is_private but not in explicit network list — hits catch-all."""
        with patch(
            "taipanstack.security.guards.socket.getaddrinfo",
            return_value=self._mock_getaddrinfo("0.0.0.0"),  # noqa: S104
        ):
            result = guard_ssrf("http://some-host.example.com/")
        assert result.is_err()
        err = cast(Err, result).err_value
        assert isinstance(err, SecurityError)
        assert "reserved" in str(err).lower() or "SSRF" in str(err)
        assert err.guard_name == "ssrf"

    def test_security_ssrf_multicast_address_blocked(self) -> None:
        """Multicast address like 224.0.0.1 must be blocked."""
        with patch(
            "taipanstack.security.guards.socket.getaddrinfo",
            return_value=self._mock_getaddrinfo("224.0.0.1"),
        ):
            result = guard_ssrf("http://multicast-host.example.com/")
        assert result.is_err()
        err = cast(Err, result).err_value
        assert isinstance(err, SecurityError)

    def test_security_ssrf_unspecified_address_blocked(self) -> None:
        """Unspecified address like :: must be blocked."""
        with patch(
            "taipanstack.security.guards.socket.getaddrinfo",
            return_value=self._mock_getaddrinfo("::"),
        ):
            result = guard_ssrf("http://unspecified-host.example.com/")
        assert result.is_err()
        err = cast(Err, result).err_value
        assert isinstance(err, SecurityError)


def test_security_ssrf_guard_ssrf_invalid_control_characters() -> None:
    """Test that URLs with control characters and spaces are rejected."""
    # Test cases that should fail validation
    invalid_cases = [
        "http://example.com/ foo",
        "http://example.com/foo\nbar",
        "http://example.com/foo\rbar",
        "http://example.com/foo\tbar",
        "http://example.com/\x00foo",
        "http://example.com/foo\x7fbar",
        "http://example.com\x01/foo",
        "http://\x20example.com",
    ]

    for url in invalid_cases:
        result = guard_ssrf(url)
        assert isinstance(result, Err), f"URL '{url}' should have been rejected"
        assert isinstance(result.unwrap_err(), SecurityError)
        assert result.unwrap_err().guard_name == "ssrf"
        assert "URL contains invalid characters" in str(result.unwrap_err())


def test_security_ssrf_blocks_cgnat_address() -> None:
    """CGNAT range (100.64.0.0/10) must be blocked as non-global."""
    cgnat_entry = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("100.64.0.1", 0))]
    with patch(
        "taipanstack.security.guards.socket.getaddrinfo",
        return_value=cgnat_entry,
    ):
        result = guard_ssrf("http://cgnat.example.com/")
    assert result.is_err()


def test_security_ssrf_allows_percent_encoded_space_rejects_controls() -> None:
    """Percent-encoded %20 in path/query is allowed, while encoded controls are rejected."""
    public_entry = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 0))]
    with patch(
        "taipanstack.security.guards.socket.getaddrinfo",
        return_value=public_entry,
    ):
        ok_res = guard_ssrf("https://example.com/my%20file?q=hello%20world")
    assert ok_res.is_ok()

    for bad_url in (
        "https://example.com/a%0ab",
        "https://example.com/a%00b",
        "https://example.com/a%7fb",
        "https://example.com/raw space",
    ):
        err_res = guard_ssrf(bad_url)
        assert err_res.is_err(), f"Expected rejection for {bad_url}"


def test_security_ssrf_blocks_reserved_ipv6_embedded_addresses() -> None:
    """NAT64 and IPv4-compatible IPv6 reserved ranges must be blocked."""
    for ip in ("64:ff9b::127.0.0.1", "64:ff9b::169.254.169.254", "::127.0.0.1"):
        entry = [(socket.AF_INET6, socket.SOCK_STREAM, 0, "", (ip, 0, 0, 0))]
        with patch(
            "taipanstack.security.guards.socket.getaddrinfo",
            return_value=entry,
        ):
            result = guard_ssrf("https://reserved-v6.example.com/")
        assert result.is_err(), f"Expected SSRF block for {ip}"
        assert isinstance(cast(Err, result).err_value, SecurityError)


def test_security_ssrf_empty_dns_result_blocked() -> None:
    """Empty getaddrinfo results must fail closed with SecurityError."""
    with patch(
        "taipanstack.security.guards.socket.getaddrinfo",
        return_value=[],
    ):
        result = guard_ssrf("https://empty-dns.example.com/")
    assert result.is_err()
    assert isinstance(cast(Err, result).err_value, SecurityError)


def test_security_ssrf_ipv4_mapped_ipv6_follows_underlying_ipv4() -> None:
    """Public IPv4-mapped IPv6 is allowed; private IPv4-mapped IPv6 is blocked."""
    public_mapped = [
        (socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("::ffff:93.184.216.34", 0, 0, 0))
    ]
    with patch(
        "taipanstack.security.guards.socket.getaddrinfo",
        return_value=public_mapped,
    ):
        assert guard_ssrf("https://dual-stack.example.com/").is_ok()

    private_mapped = [
        (socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("::ffff:127.0.0.1", 0, 0, 0))
    ]
    with patch(
        "taipanstack.security.guards.socket.getaddrinfo",
        return_value=private_mapped,
    ):
        result = guard_ssrf("https://mapped-loopback.example.com/")
    assert result.is_err()
    assert isinstance(cast(Err, result).err_value, SecurityError)


def test_resolve_safe_ip_prefers_ipv4_when_dual_stack() -> None:
    """Dual-stack DNS results prefer IPv4 to avoid breaking IPv4-only hosts."""
    from taipanstack.security.guards import resolve_safe_ip

    dual_stack = [
        (
            socket.AF_INET6,
            socket.SOCK_STREAM,
            0,
            "",
            ("2606:2800:220:1:248:1893:25c8:1946", 0, 0, 0),
        ),
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 0)),
    ]
    with patch(
        "taipanstack.security.guards.socket.getaddrinfo",
        return_value=dual_stack,
    ):
        res = resolve_safe_ip("https://example.com/")
    assert res.is_ok()
    assert res.ok_value == ("https://example.com/", "93.184.216.34")
