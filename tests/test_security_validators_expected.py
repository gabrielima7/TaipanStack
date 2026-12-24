"""Tests for taipanstack.security.validators module."""

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from taipanstack.security.validators import (
    validate_email,
    validate_project_name,
    validate_python_version,
    validate_url,
)


class TestValidateProjectName:
    """Tests for validate_project_name function."""

    def test_security_validators_valid_project_name(self) -> None:
        """Test valid project names pass."""
        assert validate_project_name("my_project") == "my_project"
        assert validate_project_name("MyProject") == "MyProject"
        assert validate_project_name("my-project") == "my-project"
        assert validate_project_name("myproject123") == "myproject123"

    def test_security_validators_empty_name_rejected(self) -> None:
        """Test empty names are rejected."""
        with pytest.raises(ValueError, match="cannot be empty"):
            validate_project_name("")

    def test_security_validators_name_must_start_with_letter(
        self,
    ) -> None:
        """Test names must start with a letter."""
        with pytest.raises(ValueError, match="must start with a letter"):
            validate_project_name("123project")

    def test_security_validators_reserved_names_rejected(
        self,
    ) -> None:
        """Test reserved names are rejected."""
        with pytest.raises(ValueError, match="is reserved"):
            validate_project_name("test")

    def test_security_validators_max_length_enforced(self) -> None:
        """Test max length is enforced."""
        with pytest.raises(ValueError, match="exceeds maximum length"):
            validate_project_name("a" * 101)


class TestValidatePythonVersion:
    """Tests for validate_python_version function."""

    def test_security_validators_valid_versions(self) -> None:
        """Test valid Python versions pass."""
        assert validate_python_version("3.10") == "3.10"
        assert validate_python_version("3.11") == "3.11"
        assert validate_python_version("3.12") == "3.12"

    def test_security_validators_invalid_format_rejected(
        self,
    ) -> None:
        """Test invalid formats are rejected."""
        with pytest.raises(ValueError, match="Invalid version format"):
            validate_python_version("python3.10")

        with pytest.raises(ValueError, match="Invalid version format"):
            validate_python_version("3.10.5")

    def test_security_validators_unsupported_version_rejected(
        self,
    ) -> None:
        """Test unsupported versions are rejected."""
        with pytest.raises(ValueError, match="not supported"):
            validate_python_version("3.9")

        with pytest.raises(ValueError, match="Only Python 3.x"):
            validate_python_version("2.7")

    def test_security_validators_invalid_version_numbers_value_error(
        self,
    ) -> None:
        """Test ValueError is raised when version numbers are invalid."""
        from unittest.mock import patch

        with patch("taipanstack.security.validators.re.match") as mock_match:
            mock_match.return_value = True
            with pytest.raises(ValueError, match="Invalid version numbers in 'a.b'"):
                validate_python_version("a.b")

    def test_security_validators_massive_version_string_fuzzing(
        self,
    ) -> None:
        """Test system does not crash on massive integer strings (DoS protection)."""
        # Create a massive string that exceeds Python's integer string conversion limit (4300)
        massive_version = "3." + "9" * 5000
        with pytest.raises(ValueError, match="Version string exceeds maximum length"):
            validate_python_version(massive_version)

    @given(st.text(min_size=21, max_size=5000))
    @settings(suppress_health_check=[HealthCheck.differing_executors])
    def test_security_validators_validate_python_version_fuzzing_hypothesis(
        self, massive_version: str
    ) -> None:
        """Property-based test: bombard with massive strings to ensure no DoS crashes."""
        with pytest.raises(ValueError):
            validate_python_version(massive_version)


class TestValidateEmail:
    """Tests for validate_email function."""

    def test_security_validators_valid_emails(self) -> None:
        """Test valid emails pass."""
        assert validate_email("user@example.com") == "user@example.com"
        assert validate_email("user.name@example.com") == "user.name@example.com"
        assert validate_email("user+tag@example.com") == "user+tag@example.com"

    def test_security_validators_empty_email_rejected(self) -> None:
        """Test empty emails are rejected."""
        with pytest.raises(ValueError, match="cannot be empty"):
            validate_email("")

    def test_security_validators_invalid_format_rejected(
        self,
    ) -> None:
        """Test invalid formats are rejected."""
        with pytest.raises(ValueError, match="Invalid email format"):
            validate_email("not-an-email")

        with pytest.raises(ValueError, match="Invalid email format"):
            validate_email("user@")


class TestValidateUrl:
    """Tests for validate_url function."""

    def test_security_validators_valid_urls(self) -> None:
        """Test valid URLs pass."""
        assert validate_url("https://example.com") == "https://example.com"
        assert validate_url("http://localhost:8080") == "http://localhost:8080"
        assert (
            validate_url("https://api.github.com/repos")
            == "https://api.github.com/repos"
        )

    def test_security_validators_empty_url_rejected(self) -> None:
        """Test empty URLs are rejected."""
        with pytest.raises(ValueError, match="cannot be empty"):
            validate_url("")

    def test_security_validators_missing_scheme_rejected(
        self,
    ) -> None:
        """Test URLs without scheme are rejected."""
        with pytest.raises(ValueError, match="must have a scheme"):
            validate_url("example.com")

    def test_security_validators_invalid_scheme_rejected(
        self,
    ) -> None:
        """Test invalid schemes are rejected."""
        with pytest.raises(ValueError, match="not allowed"):
            validate_url("ftp://example.com")

    def test_security_validators_invalid_format_parsing_error(
        self,
    ) -> None:
        """Test URL parsing ValueError is caught and re-raised."""
        with pytest.raises(ValueError, match="Invalid URL format: Invalid IPv6 URL"):
            validate_url("http://[::1")

    def test_security_validators_out_of_range_port_parsing_error(
        self,
    ) -> None:
        """Test URL with an out of range port raises ValueError."""
        with pytest.raises(ValueError, match="Invalid URL format: Port out of range"):
            validate_url("http://example.com:99999999999")


def test_security_validators_type_error_message_for_tuple_expected_types() -> None:
    """Test tuple-type message path in _validate_type helper."""
    from taipanstack.security.validators import _validate_type, validate_python_version

    with pytest.raises(TypeError, match="Version must be str, got tuple"):
        validate_python_version((3, 11))

    with pytest.raises(TypeError, match="Value must be int \\| str, got list"):
        _validate_type([], (int, str), "Value")

    with pytest.raises(TypeError, match="Value must be int, got bool"):
        _validate_type(True, int, "Value")


def test_security_validators_validate_url_allows_percent_encoded_space() -> None:
    """Percent-encoded %20 is allowed while raw spaces and encoded controls are rejected."""
    url = "https://example.com/my%20file?q=hello%20world"
    assert validate_url(url) == url

    for bad_url in (
        "https://example.com/raw space",
        "https://example.com/a%0ab",
        "https://example.com/a%00b",
        "https://example.com/a%7fb",
        "https://exa%20mple.com/",
        "https://exa%2520mple.com/",
    ):
        with pytest.raises(ValueError, match="invalid characters"):
            validate_url(bad_url)

    with pytest.raises(ValueError, match="invalid characters"):
        validate_email("a b@example.com")


def test_security_validators_validate_type_rejects_bool_in_int_tuple() -> None:
    """Reject bool for tuple specs containing int unless bool is explicitly allowed."""
    from taipanstack.security.validators import _validate_type

    with pytest.raises(TypeError, match=r"Value must be int \| str, got bool"):
        _validate_type(True, (int, str), "Value")

    _validate_type(True, (int, bool), "Value")


def test_security_validators_validate_url_scheme_case_insensitive() -> None:
    """Allow URL schemes matched case-insensitively."""
    assert (
        validate_url("https://example.com", allowed_schemes=("HTTPS",))
        == "https://example.com"
    )


def test_security_validators_validate_url_rejects_leading_and_consecutive_dot_tld() -> (
    None
):
    """Reject domains with leading or consecutive dots as invalid TLDs."""
    for bad_url in ("https://.com", "https://a..b.com"):
        with pytest.raises(ValueError, match="URL domain must have a TLD"):
            validate_url(bad_url)


def test_security_validators_validate_url_rejects_backslashes_in_netloc() -> None:
    """Reject raw and percent-encoded backslashes in URL netloc."""
    for bad_url in (
        r"https://evil.com\@trusted.com",
        "https://evil.com%5c@trusted.com",
    ):
        with pytest.raises(ValueError, match="URL contains invalid characters"):
            validate_url(bad_url)
