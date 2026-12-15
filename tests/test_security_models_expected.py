"""Tests for secure models."""

import json

import pytest
from pydantic import BaseModel, SecretStr

from taipanstack.security.models import SecureBaseModel
from taipanstack.utils.logging import REDACTED_VALUE


class TestSecureBaseModel:
    """Tests for the SecureBaseModel."""

    def test_security_models_model_dump_masks_sensitive_fields(
        self,
    ) -> None:
        """Test that model_dump redacts sensitive keys."""

        class User(SecureBaseModel):
            username: str
            password: str
            secret_token: str
            api_key: SecretStr

        user = User(
            username="testuser",
            password="supersecretpassword",
            secret_token="tok_12345",
            api_key=SecretStr("real_api_key"),
        )

        dumped = user.model_dump()
        assert dumped["username"] == "testuser"
        assert dumped["password"] == REDACTED_VALUE
        assert dumped["secret_token"] == REDACTED_VALUE
        assert dumped["api_key"] == REDACTED_VALUE

    def test_security_models_model_dump_json_masks_sensitive_fields(
        self,
    ) -> None:
        """Test that model_dump_json redacts sensitive keys."""

        class Config(SecureBaseModel):
            app_name: str
            db_password: str

        config = Config(app_name="MyApp", db_password="db_secret_pass")
        json_str = config.model_dump_json()

        parsed = json.loads(json_str)
        assert parsed["app_name"] == "MyApp"
        assert parsed["db_password"] == REDACTED_VALUE

    def test_security_models_nested_masking(self) -> None:
        """Test masking works on nested models."""

        class DbConfig(BaseModel):
            password: str
            port: int

        class AppConfig(SecureBaseModel):
            debug: bool
            db: list[DbConfig]

        config = AppConfig(
            debug=True,
            db=[
                DbConfig(password="pass1", port=5432),
                DbConfig(password="pass2", port=5433),
            ],
        )

        dumped = config.model_dump()
        assert dumped["debug"] is True
        assert dumped["db"][0]["port"] == 5432
        assert dumped["db"][0]["password"] == REDACTED_VALUE
        assert dumped["db"][1]["password"] == REDACTED_VALUE

    def test_security_models_model_dump_json_with_indent(
        self,
    ) -> None:
        """Test model_dump_json with indent."""

        class ApiKeyObj(SecureBaseModel):
            api_key: str

        obj = ApiKeyObj(api_key="123")
        json_str = obj.model_dump_json(indent=2)
        assert "{\n" in json_str
        assert REDACTED_VALUE in json_str

    def test_security_models_str_and_repr_mask_sensitive_fields(
        self,
    ) -> None:
        """Test that str() and repr() redact sensitive keys."""

        class User(SecureBaseModel):
            username: str
            password: str

        user = User(username="admin", password="super_secret_password")

        user_str = str(user)
        user_repr = repr(user)

        assert "admin" in user_str
        assert "super_secret_password" not in user_str
        assert REDACTED_VALUE in user_str

        assert "admin" in user_repr
        assert "super_secret_password" not in user_repr
        assert REDACTED_VALUE in user_repr

    def test_security_models_masking_disabled_when_no_regex(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test that data is returned verbatim when no regex is active."""
        from taipanstack.utils import logging as logging_mod

        monkeypatch.setattr(logging_mod, "_SENSITIVE_KEY_REGEX", None)

        class SimpleModel(SecureBaseModel):
            password: str

        obj = SimpleModel(password="will_not_be_masked")
        dumped = obj.model_dump()
        assert dumped["password"] == "will_not_be_masked"

    def test_security_models_max_recursion_depth(self) -> None:
        from taipanstack.security.models import _redact

        data: dict[str, object] = {}
        curr = data
        for _ in range(105):
            curr["test"] = {}
            curr = curr["test"]  # type: ignore
        assert _redact(data)["test"] != {}

    def test_security_models_collection_types(self) -> None:
        from taipanstack.security.models import _redact

        data_tuple = ("password", "12345")
        data_set = {"password", "12345"}
        assert _redact(data_tuple) == data_tuple
        assert _redact(data_set) == data_set

    def test_security_models_collection_types_with_sensitive_keys(self) -> None:
        from taipanstack.security.models import _redact

        # Test tuple with dict inside that has sensitive keys
        data_tuple = ({"password": "secret_password"},)
        masked_tuple = _redact(data_tuple)
        assert isinstance(masked_tuple, tuple)
        assert masked_tuple[0]["password"] == REDACTED_VALUE

        # Test set with tuple inside (can't have dict in set)
        data_set = {("password", "secret_password")}
        masked_set = _redact(data_set)
        assert isinstance(masked_set, set)

    def test_security_models_circular_reference_protection(self) -> None:
        class Container(SecureBaseModel):
            payload: object

        cyclic: dict[str, object] = {"password": "top_secret"}
        cyclic["self"] = cyclic

        model = Container(payload=cyclic)
        dumped = model.model_dump()
        assert dumped["payload"]["password"] == REDACTED_VALUE
        assert "top_secret" not in str(dumped)
        assert dumped["payload"]["self"]["self"] == REDACTED_VALUE

    def test_security_models_shared_non_cyclic_reference_preserved(self) -> None:
        class Container(SecureBaseModel):
            payload: object

        shared = {"city": "Fortaleza", "password": "secret"}
        model = Container(payload={"billing": shared, "shipping": shared})
        dumped = model.model_dump()
        assert dumped["payload"]["billing"] == {
            "city": "Fortaleza",
            "password": REDACTED_VALUE,
        }
        assert dumped["payload"]["shipping"] == {
            "city": "Fortaleza",
            "password": REDACTED_VALUE,
        }

    def test_security_models_repr_redacts_nested_structures(self) -> None:
        """Test that str() and repr() redact nested dicts, lists, tuples, and models."""

        class DbConfig(BaseModel):
            password: str
            port: int

        class NestedSecure(SecureBaseModel):
            api_key: str
            label: str

        class AppConfig(SecureBaseModel):
            meta: dict[str, object]
            dbs: list[DbConfig]
            pair: tuple[dict[str, str], str]
            nested_secure: NestedSecure

        config = AppConfig(
            meta={"token": "tok_secret", "env": "prod"},
            dbs=[DbConfig(password="db_secret", port=5432)],
            pair=({"secret_key": "tuple_secret"}, "ok"),
            nested_secure=NestedSecure(api_key="nested_api_secret", label="v1"),
        )

        for rendered in (repr(config), str(config)):
            assert "tok_secret" not in rendered
            assert "db_secret" not in rendered
            assert "tuple_secret" not in rendered
            assert "nested_api_secret" not in rendered
            assert "prod" in rendered
            assert "5432" in rendered
            assert "v1" in rendered
            assert REDACTED_VALUE in rendered

    def test_security_models_repr_handles_cycles_depth_and_disabled_regex(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test repr handles circular refs, max depth, and disabled redaction."""
        from taipanstack.utils import logging as logging_mod

        class Container(SecureBaseModel):
            payload: object

        cyclic: dict[str, object] = {"password": "cycle_secret"}
        cyclic["self"] = cyclic
        rendered_cyclic = repr(Container(payload=cyclic))
        assert "cycle_secret" not in rendered_cyclic
        assert REDACTED_VALUE in rendered_cyclic

        deep: dict[str, object] = {}
        curr = deep
        for _ in range(105):
            curr["next"] = {}
            curr = curr["next"]  # type: ignore[assignment]
        assert logging_mod.MAX_DEPTH_VALUE in repr(Container(payload=deep))

        monkeypatch.setattr(logging_mod, "_SENSITIVE_KEY_REGEX", None)
        plain = Container(payload={"password": "visible_when_disabled"})
        assert "visible_when_disabled" in repr(plain)

    def test_security_models_repr_redacts_mappings_sets_and_model_cycles(self) -> None:
        """Test repr redacts MappingProxyType, sets/frozensets, and cyclic models."""
        from types import MappingProxyType

        from pydantic import ConfigDict

        class FrozenPlain(BaseModel):
            model_config = ConfigDict(frozen=True)
            password: str

        class CyclicPlain(BaseModel):
            payload: object

        class Container(SecureBaseModel):
            payload: object

        container = Container(
            payload={
                "proxy": MappingProxyType({"api_key": "proxy_secret", "ok": 1}),
                "plain_set": {"alpha"},
                "plain_frozenset": frozenset({"beta"}),
                "model_set": {FrozenPlain(password="set_model_secret")},
            }
        )
        rendered = repr(container)
        assert "proxy_secret" not in rendered
        assert "set_model_secret" not in rendered
        assert "alpha" in rendered
        assert "beta" in rendered
        assert REDACTED_VALUE in rendered

        # Self-referencing SecureBaseModel must not hit RecursionError
        self_dict: dict[str, object] = {"password": "self_secret"}
        self_model = Container(payload=self_dict)
        self_dict["self"] = self_model
        rendered_self = repr(self_model)
        assert "self_secret" not in rendered_self
        assert REDACTED_VALUE in rendered_self

        # Cyclic plain BaseModel must not leak or hit RecursionError
        plain_dict: dict[str, object] = {"password": "plain_cycle_secret"}
        plain_model = CyclicPlain(payload=plain_dict)
        plain_dict["model"] = plain_model
        rendered_plain = repr(Container(payload=plain_model))
        assert "plain_cycle_secret" not in rendered_plain
        assert REDACTED_VALUE in rendered_plain
