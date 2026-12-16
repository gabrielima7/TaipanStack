"""Tests for the secure JWT module."""

import datetime

import jwt
import pytest

from taipanstack.security.jwt import decode_jwt, encode_jwt


class TestEncodeJWT:
    """Tests for encode_jwt."""

    def test_security_jwt_encode_success(self) -> None:
        """Test successful encoding of a JWT."""
        payload = {"sub": "user_123", "aud": "my_app"}
        secret = "super_secret_key_that_is_at_least_32_bytes_long"

        result = encode_jwt(payload, secret)
        assert result.is_ok()
        token = result.unwrap()
        assert isinstance(token, str)
        assert len(token) > 0

    def test_security_jwt_encode_rejects_none_algorithm(self) -> None:
        """Test that encoding explicitly rejects the 'none' algorithm."""
        payload = {"sub": "user_123"}
        secret = "super_secret_key_that_is_at_least_32_bytes_long"

        result = encode_jwt(payload, secret, algorithm="none")
        assert result.is_err()
        assert isinstance(result.err_value, ValueError)
        assert "explicitly disallowed" in str(result.err_value)

        result2 = encode_jwt(payload, secret, algorithm="nOnE")
        assert result2.is_err()
        assert isinstance(result2.err_value, ValueError)


class TestDecodeJWT:
    """Tests for decode_jwt."""

    def test_security_jwt_decode_success(self) -> None:
        """Test successful decoding of a fully validated JWT."""
        secret = "super_secret_key_that_is_at_least_32_bytes_long"
        # Calculate Future expiration time manually since PyJWT uses naive UTC heavily
        exp_time = datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1)
        payload = {"sub": "user_123", "aud": "my_app", "exp": exp_time}

        # We know encode works from encode_success
        token = jwt.encode(payload, secret, algorithm="HS256")

        result = decode_jwt(token, secret, algorithms=["HS256"], audience="my_app")
        assert result.is_ok()
        decoded = result.unwrap()
        assert decoded["sub"] == "user_123"
        assert decoded["aud"] == "my_app"

    def test_security_jwt_decode_rejects_none_algorithm(self) -> None:
        """Test that mapping 'none' algorithm to decode is blocked."""
        secret = "super_secret_key_that_is_at_least_32_bytes_long"
        result = decode_jwt(
            "some.token.str", secret, algorithms=["HS256", "none"], audience="my_app"
        )
        assert result.is_err()
        assert isinstance(result.err_value, ValueError)
        assert "explicitly disallowed" in str(result.err_value)

    def test_security_jwt_decode_requires_exp(self) -> None:
        """Test that decoding strictly requires an 'exp' claim."""
        secret = "super_secret_key_that_is_at_least_32_bytes_long"
        # Omit 'exp'
        payload = {"sub": "user_123", "aud": "my_app"}
        token = jwt.encode(payload, secret, algorithm="HS256")

        result = decode_jwt(token, secret, algorithms=["HS256"], audience="my_app")
        assert result.is_err()
        assert isinstance(result.err_value, jwt.exceptions.MissingRequiredClaimError)

    def test_security_jwt_decode_requires_aud(self) -> None:
        """Test that decoding strictly requires an 'aud' claim."""
        secret = "super_secret_key_that_is_at_least_32_bytes_long"
        exp_time = datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1)
        # Omit 'aud'
        payload = {"sub": "user_123", "exp": exp_time}
        token = jwt.encode(payload, secret, algorithm="HS256")

        result = decode_jwt(token, secret, algorithms=["HS256"], audience="my_app")
        assert result.is_err()
        assert isinstance(result.err_value, jwt.exceptions.MissingRequiredClaimError)

    def test_security_jwt_decode_invalid_signature(self) -> None:
        """Test that decoding fails with wrong secret."""
        secret = "super_secret_key_that_is_at_least_32_bytes_long"
        exp_time = datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1)
        payload = {"sub": "user_123", "aud": "my_app", "exp": exp_time}
        token = jwt.encode(payload, secret, algorithm="HS256")

        result = decode_jwt(
            token,
            "wrong_secret_that_is_at_least_32_bytes_long",
            algorithms=["HS256"],
            audience="my_app",
        )
        assert result.is_err()
        assert isinstance(result.err_value, jwt.exceptions.InvalidSignatureError)

    def test_security_jwt_decode_expired_token(self) -> None:
        """Test that decoding explicitly fails for expired tokens."""
        secret = "super_secret_key_that_is_at_least_32_bytes_long"
        # Expired 1 hour ago
        exp_time = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=1)
        payload = {"sub": "user_123", "aud": "my_app", "exp": exp_time}
        token = jwt.encode(payload, secret, algorithm="HS256")

        result = decode_jwt(token, secret, algorithms=["HS256"], audience="my_app")
        assert result.is_err()
        assert isinstance(result.err_value, jwt.exceptions.ExpiredSignatureError)

    def test_security_jwt_decode_wrong_audience(self) -> None:
        """Test that decoding fails if audience doesn't match."""
        secret = "super_secret_key_that_is_at_least_32_bytes_long"
        exp_time = datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1)
        payload = {"sub": "user_123", "aud": "other_app", "exp": exp_time}
        token = jwt.encode(payload, secret, algorithm="HS256")

        result = decode_jwt(token, secret, algorithms=["HS256"], audience="my_app")
        assert result.is_err()
        assert isinstance(result.err_value, jwt.exceptions.InvalidAudienceError)

    def test_security_jwt_encode_rejects_non_string(self) -> None:
        """Test encoding rejects non-string inputs."""
        payload = {"sub": "user_123"}
        secret = "super_secret_key_that_is_at_least_32_bytes_long"

        # Not string secret
        result = encode_jwt(payload, 123)
        assert result.is_err()
        assert isinstance(result.err_value, TypeError)

        # Not string algorithm
        result2 = encode_jwt(payload, secret, algorithm=123)
        assert result2.is_err()
        assert isinstance(result2.err_value, TypeError)

    def test_security_jwt_decode_rejects_non_string(self) -> None:
        """Test decode explicitly checks non string algorithms properly."""
        secret = "super_secret_key_that_is_at_least_32_bytes_long"

        # Not string algorithms list
        result = decode_jwt("some.token", secret, algorithms="HS256", audience="my_app")
        assert result.is_err()
        assert isinstance(result.err_value, TypeError)

        # Non string algorithm in list
        result = decode_jwt("some.token", secret, algorithms=[123], audience="my_app")
        assert result.is_err()

    def test_security_jwt_decode_rejects_non_ascii_algorithm(self) -> None:
        """Test decode with non-ascii algorithm handles it gracefully."""
        secret = "super_secret_key_that_is_at_least_32_bytes_long"
        # We pass a non-ascii algorithm "none😊"
        result = decode_jwt(
            "some.token", secret, algorithms=["HS256", "none😊"], audience="my_app"
        )
        assert result.is_err()

    def test_security_jwt_encode_rejects_non_ascii_algorithm(self) -> None:
        """Test encode with non-ascii algorithm handles it gracefully."""
        payload = {"sub": "user_123"}
        secret = "super_secret_key_that_is_at_least_32_bytes_long"

        # It shouldn't crash with TypeError from compare_digest
        result = encode_jwt(payload, secret, algorithm="none😊")
        assert result.is_err()

    def test_security_jwt_decode_algorithms_not_list(self) -> None:
        """Test decode rejects algorithms that are not a list."""
        secret = "super_secret_key_that_is_at_least_32_bytes_long"
        result = decode_jwt("some.token", secret, algorithms="HS256", audience="my_app")
        assert result.is_err()
        assert isinstance(result.err_value, TypeError)

    def test_security_jwt_decode_audience_invalid_type(self) -> None:
        """Test decode rejects audience that is not string or iterable."""
        secret = "super_secret_key_that_is_at_least_32_bytes_long"
        result = decode_jwt("some.token", secret, algorithms=["HS256"], audience=123)
        assert result.is_err()
        assert isinstance(result.err_value, TypeError)

    def test_security_jwt_decode_secret_not_string(self) -> None:
        """Test decode explicitly checks non string secret."""
        result = decode_jwt("some.token", 123, algorithms=["HS256"], audience="my_app")
        assert result.is_err()
        assert isinstance(result.err_value, TypeError)

    def test_security_jwt_decode_algorithms_contains_non_string(self) -> None:
        """Test decode algorithms checks."""
        secret = "super_secret_key_that_is_at_least_32_bytes_long"

        result = decode_jwt(
            "some.token", secret, algorithms=["HS256", 123], audience="my_app"
        )
        assert result.is_err()

    def test_security_jwt_decode_with_none_alg(self) -> None:
        secret = "super_secret_key_that_is_at_least_32_bytes_long"
        result = decode_jwt(
            "some.token", secret, algorithms=["none"], audience="my_app"
        )
        assert result.is_err()
        assert isinstance(result.err_value, ValueError)


def test_jwt_decode_audience_type_error():
    from taipanstack.security.jwt import decode_jwt

    res = decode_jwt("token", "secret", algorithms=["HS256"], audience=[123])
    assert res.is_err()
    assert "strings" in str(res.err()).lower()


def test_security_jwt_decode_frozenset_audience() -> None:
    """decode_jwt accepts frozenset audiences and validates element types."""
    secret = "super_secret_key_that_is_at_least_32_bytes_long"
    exp_time = datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1)
    token = jwt.encode(
        {"sub": "user_123", "aud": "my_app", "exp": exp_time},
        secret,
        algorithm="HS256",
    )

    ok_res = decode_jwt(
        token, secret, algorithms=["HS256"], audience=frozenset({"my_app", "other"})
    )
    assert ok_res.is_ok()
    assert ok_res.unwrap()["aud"] == "my_app"

    bad_res = decode_jwt(
        token,
        secret,
        algorithms=["HS256"],
        audience=frozenset({123}),  # type: ignore[arg-type]
    )
    assert bad_res.is_err()
    assert isinstance(bad_res.err_value, TypeError)


class TestJwtEdgeCases:
    """Tests for empty secret, bytes secret, and empty algorithms."""

    def test_security_jwt_rejects_empty_secret(self) -> None:
        res_enc = encode_jwt({"sub": "1"}, "")
        assert res_enc.is_err()
        assert isinstance(res_enc.err_value, ValueError)

        res_dec = decode_jwt("a.b.c", "", algorithms=["HS256"], audience="app")
        assert res_dec.is_err()
        assert isinstance(res_dec.err_value, ValueError)

    def test_security_jwt_accepts_bytes_secret(self) -> None:
        import time

        secret = b"super_secret_bytes_key_at_least_32_bytes_long"
        payload = {"sub": "1", "aud": "app", "exp": int(time.time()) + 300}
        enc = encode_jwt(payload, secret)
        assert enc.is_ok()
        dec = decode_jwt(enc.unwrap(), secret, algorithms=["HS256"], audience="app")
        assert dec.is_ok()
        assert dec.unwrap()["sub"] == "1"

    def test_security_jwt_rejects_empty_algorithms(self) -> None:
        secret = "super_secret_key_that_is_at_least_32_bytes_long"
        res = decode_jwt("a.b.c", secret, algorithms=[], audience="app")
        assert res.is_err()
        assert isinstance(res.err_value, ValueError)


@pytest.mark.parametrize(
    "bad_audience", ["", "   ", [], (), set(), frozenset(), [""], ["  "]]
)
def test_security_jwt_decode_rejects_empty_audience(bad_audience: object) -> None:
    """decode_jwt must reject empty audience strings and empty collections."""
    result = decode_jwt(
        "a.b.c",
        "secret",
        algorithms=["HS256"],
        audience=bad_audience,  # type: ignore[arg-type]
    )
    assert result.is_err()
    assert isinstance(result.unwrap_err(), ValueError)
