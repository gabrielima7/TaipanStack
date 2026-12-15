"""Secure base models."""

import json
from collections.abc import Callable, Iterator, Mapping
from typing import TYPE_CHECKING, Literal, TypeAlias, cast

from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:
    from pydantic.main import IncEx
else:
    IncEx: TypeAlias = set[int] | set[str] | dict[int, object] | dict[str, object]

from taipanstack.utils import logging as _logging
from taipanstack.utils.logging import (
    MAX_DEPTH_VALUE,
    MAX_REDACT_DEPTH,
    REDACTED_VALUE,
    _is_sensitive,
    _redact,
)

__all__ = ["SecureBaseModel"]


def _is_sensitive_key(key: object) -> bool:
    """Check if a given key is considered sensitive."""
    return _is_sensitive(key, _logging._SENSITIVE_KEY_REGEX)


def _redact_repr_set(
    value: set[object] | frozenset[object],
    seen: set[int],
    depth: int,
) -> object:
    """Redact a set or frozenset, falling back to list if items become unhashable."""
    items = [_redact_repr_value(item, seen, depth + 1) for item in value]
    try:
        return frozenset(items) if isinstance(value, frozenset) else set(items)
    except TypeError:
        return items


def _redact_repr_pairs(
    pairs: Iterator[tuple[object, object]],
    seen: set[int],
    depth: int,
) -> dict[object, object]:
    """Redact key-value pairs for repr/str."""
    return {
        k: REDACTED_VALUE
        if _is_sensitive_key(k)
        else _redact_repr_value(v, seen, depth + 1)
        for k, v in pairs
    }


def _redact_repr_value(
    value: object,
    seen: set[int],
    depth: int = 0,
) -> object:
    """Redact nested collections and plain Pydantic models for repr/str."""
    if depth > MAX_REDACT_DEPTH:
        return MAX_DEPTH_VALUE
    if _logging._SENSITIVE_KEY_REGEX is None:
        return value
    obj_id = id(value)
    if obj_id in seen:
        return REDACTED_VALUE
    if isinstance(value, SecureBaseModel) or not isinstance(
        value,
        (BaseModel, Mapping, list, tuple, set, frozenset),  # type: ignore[misc]
    ):
        return value
    seen.add(obj_id)
    try:
        if isinstance(value, BaseModel):  # type: ignore[misc]
            pairs: Iterator[tuple[object, object]] = iter(value.__repr_args__())  # type: ignore[misc]
            result: object = _redact_repr_pairs(pairs, seen, depth)
        elif isinstance(value, Mapping):
            result = _redact_repr_pairs(iter(value.items()), seen, depth)
        elif isinstance(value, (set, frozenset)):
            result = _redact_repr_set(value, seen, depth)
        else:
            redacted = [_redact_repr_value(item, seen, depth + 1) for item in value]
            result = redacted if isinstance(value, list) else tuple(redacted)
        return result
    finally:
        seen.remove(obj_id)


class SecureBaseModel(BaseModel):
    """Secure base model that redacts sensitive fields when dumped."""

    model_config = ConfigDict(frozen=True)

    def __str__(self) -> str:
        """Return a string representation with sensitive fields redacted."""
        return self.__repr__()

    def __repr_args__(self) -> Iterator[tuple[str | None, object]]:
        """Provide arguments for string representation, redacting sensitive fields."""
        seen = {id(self)}
        for k, v in super().__repr_args__():
            if _is_sensitive_key(k):
                yield k, REDACTED_VALUE
            else:
                yield k, _redact_repr_value(v, seen)

    def model_dump(  # noqa: PLR0913
        self,
        *,
        mode: Literal["json", "python"] | str = "python",
        include: IncEx | None = None,
        exclude: IncEx | None = None,
        context: dict[str, object] | None = None,
        by_alias: bool | None = None,
        exclude_unset: bool = False,
        exclude_defaults: bool = False,
        exclude_none: bool = False,
        exclude_computed_fields: bool = False,
        round_trip: bool = False,
        warnings: bool | Literal["none", "warn", "error"] = True,
        fallback: Callable[[object], object] | None = None,
        serialize_as_any: bool = False,
        polymorphic_serialization: bool | None = None,
    ) -> dict[str, object]:
        """Dump the model to a dictionary, redacting sensitive fields.

        Returns:
            The redacting dictionary representation of the model.

        """
        data = super().model_dump(
            mode=mode,
            include=include,
            exclude=exclude,
            context=context,
            by_alias=by_alias,
            exclude_unset=exclude_unset,
            exclude_defaults=exclude_defaults,
            exclude_none=exclude_none,
            exclude_computed_fields=exclude_computed_fields,
            round_trip=round_trip,
            warnings=warnings,
            fallback=fallback,
            serialize_as_any=serialize_as_any,
            polymorphic_serialization=polymorphic_serialization,
        )  # type: ignore[misc]
        return cast(dict[str, object], _redact(data))  # type: ignore[misc]

    def model_dump_json(  # noqa: PLR0913
        self,
        *,
        indent: int | None = None,
        ensure_ascii: bool = False,
        include: IncEx | None = None,
        exclude: IncEx | None = None,
        context: dict[str, object] | None = None,
        by_alias: bool | None = None,
        exclude_unset: bool = False,
        exclude_defaults: bool = False,
        exclude_none: bool = False,
        exclude_computed_fields: bool = False,
        round_trip: bool = False,
        warnings: bool | Literal["none", "warn", "error"] = True,
        fallback: Callable[[object], object] | None = None,
        serialize_as_any: bool = False,
        polymorphic_serialization: bool | None = None,
    ) -> str:
        """Dump the model to a JSON string, redacting sensitive fields.

        Returns:
            The redacted JSON string representation of the model.

        """
        # Extract indent if any, as model_dump does not accept it

        # Dump to JSON-compatible dict, mask, then serialize
        dumped_dict = super().model_dump(
            mode="json",
            include=include,
            exclude=exclude,
            context=context,
            by_alias=by_alias,
            exclude_unset=exclude_unset,
            exclude_defaults=exclude_defaults,
            exclude_none=exclude_none,
            exclude_computed_fields=exclude_computed_fields,
            round_trip=round_trip,
            warnings=warnings,
            fallback=fallback,
            serialize_as_any=serialize_as_any,
            polymorphic_serialization=polymorphic_serialization,
        )  # type: ignore[misc]
        masked_dict = _redact(dumped_dict)  # type: ignore[misc]
        # We need to respect Pydantic's indent/separators if possible,
        # but json.dumps is the safest standard way.
        if indent is not None:
            return json.dumps(masked_dict, indent=indent, ensure_ascii=ensure_ascii)
        return json.dumps(masked_dict, ensure_ascii=ensure_ascii)
