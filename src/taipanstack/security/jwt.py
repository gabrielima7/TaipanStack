"""
Secure JWT Utility module.

Provides explicitly secure wrappers around PyJWT encoding and decoding,
enforcing strict validation of algorithms, expiration, and audience claims.
All operations return ``Result`` types.
"""

import secrets
from collections.abc import Iterable
from typing import TypeAlias

import jwt

from taipanstack.core.result import safe_from

__all__ = ["decode_jwt", "encode_jwt"]

JWTPayload: TypeAlias = dict[str, object]

MAX_JWT_ALGORITHMS = 10
MAX_JWT_ALGORITHM_LENGTH = 50
MAX_JWT_AUDIENCES = 10
MAX_JWT_AUDIENCE_LENGTH = 1024


def _validate_encode_payload(payload: object) -> None:
    if not isinstance(payload, dict):
        raise TypeError("Payload must be a dictionary")


def _validate_jwt_secret(secret_key: object) -> None:
    if not isinstance(secret_key, (str, bytes)):
        raise TypeError("Secret must be a string or bytes")
    if not secret_key:
        raise ValueError("Secret cannot be empty")


def _check_string_type_and_length(alg: object) -> str:
    """Validate that the algorithm is a string of valid length."""
    if not isinstance(alg, str):
        raise TypeError("Algorithm must be a string")

    if len(alg) > MAX_JWT_ALGORITHM_LENGTH:
        raise ValueError("Algorithm string is too long")

    return alg


def _is_none_algorithm(alg: str) -> bool:
    """Check if the algorithm is explicitly disallowed 'none'."""
    alg_lower = alg.strip().lower()
    return alg_lower.isascii() and secrets.compare_digest(alg_lower, "none")


def _validate_encode_algorithm(algorithm: object) -> None:
    valid_alg = _check_string_type_and_length(algorithm)
    if _is_none_algorithm(valid_alg):
        raise ValueError('Algorithm "none" is explicitly disallowed.')


@safe_from(Exception)
def encode_jwt(
    payload: JWTPayload,
    secret_key: str | bytes,
    algorithm: str = "HS256",
) -> str:
    """Encode a payload into a JWT securely.

    Explicitly rejects the "none" algorithm to prevent bypass vulnerabilities.

    Args:
        payload: Dictionary containing the JWT claims.
        secret_key: The secret key for signing the token.
        algorithm: The signing algorithm (default "HS256").

    Returns:
        The encoded JWT string.

    Raises:
        ValueError: If the "none" algorithm is specified.
        PyJWTError: If encoding fails.

    """
    _validate_encode_payload(payload)
    _validate_jwt_secret(secret_key)
    _validate_encode_algorithm(algorithm)

    return jwt.encode(payload, secret_key, algorithm=algorithm)  # nosem


def _check_disallowed_algorithm(alg: str) -> None:
    valid_alg = _check_string_type_and_length(alg)
    if _is_none_algorithm(valid_alg):
        msg = 'Algorithm "none" is explicitly disallowed for decoding.'
        raise ValueError(msg)


def _check_jwt_algorithms_type_and_length(algorithms: list[str]) -> list[str]:
    """Validate that the algorithms are a list of strings of valid length."""
    if not isinstance(algorithms, list):
        raise TypeError("Algorithms must be a list of strings")

    if not algorithms:
        raise ValueError("Algorithms list cannot be empty")

    if len(algorithms) > MAX_JWT_ALGORITHMS:
        raise ValueError("Too many algorithms provided")

    return algorithms


def _validate_jwt_algorithms(algorithms: list[str]) -> None:
    valid_algs = _check_jwt_algorithms_type_and_length(algorithms)
    for alg in valid_algs:
        _check_disallowed_algorithm(alg)


def _validate_jwt_audience_item(aud: object) -> None:
    if not isinstance(aud, str):
        raise TypeError("Audience items must be strings")
    if len(aud) > MAX_JWT_AUDIENCE_LENGTH:
        raise ValueError("Audience item string is too long")
    if not aud.strip():
        raise ValueError("Audience item cannot be empty")


def _validate_jwt_audience_collection(
    audience: list[str] | tuple[str, ...] | set[str] | frozenset[str],
) -> None:
    if not audience:
        raise ValueError("Audience collection cannot be empty")
    if len(audience) > MAX_JWT_AUDIENCES:
        raise ValueError("Too many audience items provided")

    for aud in audience:
        _validate_jwt_audience_item(aud)


def _validate_single_audience(audience: str) -> None:
    """Validate that a single audience string is non-empty and of valid length."""
    if len(audience) > MAX_JWT_AUDIENCE_LENGTH:
        raise ValueError("Audience string is too long")
    if not audience.strip():
        raise ValueError("Audience cannot be empty")


def _validate_jwt_audience(audience: str | Iterable[str]) -> None:
    if isinstance(audience, str):
        _validate_single_audience(audience)
        return

    if isinstance(audience, (list, tuple, set, frozenset)):
        _validate_jwt_audience_collection(audience)
        return

    raise TypeError("Audience must be a string or iterable of strings")


@safe_from(Exception)
def decode_jwt(
    token: str,
    secret_key: str | bytes,
    algorithms: list[str],
    audience: str | Iterable[str],
) -> JWTPayload:
    """Decode a JWT securely with strict claim validation.

    Enforces that 'exp' (expiration) and 'aud' (audience) claims are present
    and validated. Explicitly rejects the "none" algorithm.

    Args:
        token: The encoded JWT string.
        secret_key: The secret key for verifying the signature.
        algorithms: List of exactly accepted algorithms.
        audience: The expected audience(s).

    Returns:
        The decoded payload dictionary.

    Raises:
        ValueError: If the "none" algorithm is present in the `algorithms` list.
        PyJWTError: If the token is invalid, expired, or has incorrect claims.

    """
    if not isinstance(token, str):
        raise TypeError("Token must be a string")

    _validate_jwt_secret(secret_key)

    _validate_jwt_algorithms(algorithms)
    _validate_jwt_audience(audience)

    return jwt.decode(  # type: ignore[misc]
        token,
        secret_key,
        algorithms=algorithms,
        audience=audience,
        options={
            "require": ["exp", "aud"],
            "verify_signature": True,
            "verify_exp": True,
            "verify_aud": True,
        },
    )
