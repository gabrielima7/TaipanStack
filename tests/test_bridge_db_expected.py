"""Tests for the DB Bridge."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import taipanstack.bridges.db_bridge as db_mod
from taipanstack.bridges.db_bridge import ResilientDatabase, ResilientRedis
from taipanstack.core.result import Err, Ok
from taipanstack.resilience.circuit_breaker import CircuitBreaker
from taipanstack.resilience.retry import RetryConfig

# --- helpers ----------------------------------------------------------------


def _setup_sqlalchemy_mock() -> AsyncMock:
    """Create and install an AsyncSession mock on db_mod."""
    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(return_value=MagicMock())
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)

    # Install mocks on the module so the code can find them
    db_mod.AsyncSession = MagicMock(return_value=mock_session)  # type: ignore[attr-defined]
    db_mod.sa_text = MagicMock(return_value="SELECT 1")  # type: ignore[attr-defined]

    return mock_session


def _teardown_sqlalchemy_mock() -> None:
    """Remove installed mocks."""
    for attr in ("AsyncSession", "sa_text"):
        if hasattr(db_mod, attr):
            delattr(db_mod, attr)


# --- ResilientDatabase -------------------------------------------------------


class TestResilientDatabase:
    """Tests for the ResilientDatabase wrapper."""

    @pytest.mark.asyncio
    async def test_bridge_db_execute_no_sqlalchemy(self) -> None:
        """Returns Err when SQLAlchemy not installed."""
        db = ResilientDatabase(engine=MagicMock())
        with patch.object(db_mod, "_HAS_SQLALCHEMY", False):
            result = await db.execute("SELECT 1")
        assert isinstance(result, Err)
        assert isinstance(result.err_value, ImportError)

    @pytest.mark.asyncio
    async def test_bridge_db_execute_ok(self) -> None:
        """Successful execution returns Ok."""
        _setup_sqlalchemy_mock()
        try:
            with patch.object(db_mod, "_HAS_SQLALCHEMY", True):
                db = ResilientDatabase(engine=MagicMock())
                result = await db.execute("SELECT 1", commit=False)

            assert isinstance(result, Ok)
        finally:
            _teardown_sqlalchemy_mock()

    @pytest.mark.asyncio
    async def test_bridge_db_execute_with_circuit_breaker_open(
        self,
    ) -> None:
        """Returns Err when circuit breaker is OPEN."""
        breaker = CircuitBreaker(name="db", failure_threshold=1)
        breaker._record_failure(Exception("fail"))

        with patch.object(db_mod, "_HAS_SQLALCHEMY", True):
            db = ResilientDatabase(engine=MagicMock(), circuit_breaker=breaker)
            result = await db.execute("SELECT 1")

        assert isinstance(result, Err)

    @pytest.mark.asyncio
    async def test_bridge_db_execute_with_retry(self) -> None:
        """Retries on failure then succeeds."""
        mock_result = MagicMock()
        call_count = 0

        async def fake_execute(*a: object, **kw: object) -> MagicMock:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise ConnectionError("temp fail")
            return mock_result

        mock_session = _setup_sqlalchemy_mock()
        mock_session.execute = fake_execute
        try:
            with patch.object(db_mod, "_HAS_SQLALCHEMY", True):
                db = ResilientDatabase(
                    engine=MagicMock(),
                    retry_config=RetryConfig(
                        max_attempts=2, initial_delay=0.01, max_delay=0.02, jitter=False
                    ),
                )
                result = await db.execute("SELECT 1", commit=False)

            assert isinstance(result, Ok)
        finally:
            _teardown_sqlalchemy_mock()

    @pytest.mark.asyncio
    async def test_bridge_db_execute_all_retries_fail(self) -> None:
        """Returns Err when all retries exhaust."""
        mock_session = _setup_sqlalchemy_mock()
        mock_session.execute = AsyncMock(side_effect=ConnectionError("fail"))

        breaker = CircuitBreaker(name="db_fail", failure_threshold=10)

        try:
            with patch.object(db_mod, "_HAS_SQLALCHEMY", True):
                db = ResilientDatabase(
                    engine=MagicMock(),
                    retry_config=RetryConfig(
                        max_attempts=2, initial_delay=0.01, max_delay=0.02, jitter=False
                    ),
                    circuit_breaker=breaker,
                )
                result = await db.execute("SELECT 1")

            assert isinstance(result, Err)
        finally:
            _teardown_sqlalchemy_mock()

    @pytest.mark.asyncio
    async def test_bridge_db_execute_zero_attempts_returns_runtime_error(
        self,
    ) -> None:
        """A zero-attempt retry config returns the synthetic DB error."""
        _setup_sqlalchemy_mock()
        try:
            with patch.object(db_mod, "_HAS_SQLALCHEMY", True):
                db = ResilientDatabase(
                    engine=MagicMock(),
                    retry_config=RetryConfig(max_attempts=0, jitter=False),
                )
                result = await db.execute("SELECT 1", commit=False)

            assert isinstance(result, Err)
            assert isinstance(result.err_value, RuntimeError)
            assert str(result.err_value) == "Database execute failed"
        finally:
            _teardown_sqlalchemy_mock()


# --- ResilientRedis -----------------------------------------------------------


class TestResilientRedis:
    """Tests for the ResilientRedis wrapper."""

    @pytest.mark.asyncio
    async def test_bridge_db_execute_no_redis(self) -> None:
        """Returns Err when redis not installed."""
        r = ResilientRedis(client=MagicMock())
        with patch.object(db_mod, "_HAS_REDIS", False):
            result = await r.execute("GET", "key")
        assert isinstance(result, Err)
        assert isinstance(result.err_value, ImportError)

    @pytest.mark.asyncio
    async def test_bridge_db_execute_ok(self) -> None:
        """Successful Redis command returns Ok."""
        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=b"value")

        with patch.object(db_mod, "_HAS_REDIS", True):
            r = ResilientRedis(client=mock_client)
            result = await r.execute("GET", "key")

        assert isinstance(result, Ok)
        assert result.ok_value == b"value"

    @pytest.mark.asyncio
    async def test_bridge_db_execute_with_breaker_open(self) -> None:
        """Returns Err when circuit breaker is OPEN."""
        breaker = CircuitBreaker(name="redis", failure_threshold=1)
        breaker._record_failure(Exception("fail"))

        with patch.object(db_mod, "_HAS_REDIS", True):
            r = ResilientRedis(client=MagicMock(), circuit_breaker=breaker)
            result = await r.execute("GET", "key")

        assert isinstance(result, Err)

    @pytest.mark.asyncio
    async def test_bridge_db_execute_failure_records_breaker(
        self,
    ) -> None:
        """Failed command records failure on circuit breaker."""
        mock_client = AsyncMock()
        mock_client.get = AsyncMock(side_effect=ConnectionError("lost"))

        breaker = CircuitBreaker(name="redis_fail", failure_threshold=5)

        with patch.object(db_mod, "_HAS_REDIS", True):
            r = ResilientRedis(client=mock_client, circuit_breaker=breaker)
            result = await r.execute("GET", "key")

        assert isinstance(result, Err)

    @pytest.mark.asyncio
    async def test_bridge_db_execute_failure_without_breaker_returns_err(
        self,
    ) -> None:
        """Failed commands still return Err when no breaker is configured."""
        mock_client = AsyncMock()
        mock_client.get = AsyncMock(side_effect=ConnectionError("lost"))

        with patch.object(db_mod, "_HAS_REDIS", True):
            r = ResilientRedis(client=mock_client)
            result = await r.execute("GET", "key")

        assert isinstance(result, Err)


def test_bridge_db_db_bridge_import_error_coverage() -> None:
    """Test db_bridge import error fallback branches."""
    import importlib
    import sys

    original_sqlalchemy = sys.modules.pop("sqlalchemy", None)
    original_redis = sys.modules.pop("redis", None)
    sys.modules["sqlalchemy"] = None  # type: ignore
    sys.modules["redis"] = None  # type: ignore
    try:
        import taipanstack.bridges.db_bridge as db_mod

        importlib.reload(db_mod)
        assert db_mod._HAS_SQLALCHEMY is False
        assert db_mod._HAS_REDIS is False
    finally:
        if original_sqlalchemy is not None:
            sys.modules["sqlalchemy"] = original_sqlalchemy
        else:
            sys.modules.pop("sqlalchemy", None)
        if original_redis is not None:
            sys.modules["redis"] = original_redis
        else:
            sys.modules.pop("redis", None)
        importlib.reload(db_mod)


def test_bridge_db_success_coverage():
    import importlib
    import sys
    from unittest.mock import MagicMock

    # Save original modules
    original_db_bridge = sys.modules.get("taipanstack.bridges.db_bridge")

    # Fake successful import
    sys.modules["sqlalchemy"] = MagicMock()
    sys.modules["sqlalchemy.exc"] = MagicMock(OperationalError=RuntimeError)
    sys.modules["sqlalchemy.ext"] = MagicMock()
    sys.modules["sqlalchemy.ext.asyncio"] = MagicMock()

    sys.modules["redis"] = MagicMock()
    sys.modules["redis.asyncio"] = MagicMock()

    try:
        from taipanstack.bridges import db_bridge

        importlib.reload(db_bridge)

        assert db_bridge._HAS_SQLALCHEMY is True
        assert db_bridge._HAS_REDIS is True
    finally:
        # Cleanup
        sys.modules.pop("sqlalchemy", None)
        sys.modules.pop("sqlalchemy.exc", None)
        sys.modules.pop("sqlalchemy.ext", None)
        sys.modules.pop("sqlalchemy.ext.asyncio", None)
        sys.modules.pop("redis", None)
        sys.modules.pop("redis.asyncio", None)

        if original_db_bridge:
            sys.modules["taipanstack.bridges.db_bridge"] = original_db_bridge
        importlib.reload(db_bridge)


class TestDbBridgeRegressions:
    """Targeted regression tests for commit and circuit breaker recovery."""

    @pytest.mark.asyncio
    async def test_bridge_db_execute_commits_session(self) -> None:
        """Successful DB execution commits the AsyncSession."""
        mock_session = _setup_sqlalchemy_mock()
        try:
            with patch.object(db_mod, "_HAS_SQLALCHEMY", True):
                db = ResilientDatabase(engine=MagicMock())
                result = await db.execute("INSERT INTO t VALUES (1)")

            assert isinstance(result, Ok)
            mock_session.commit.assert_awaited_once()
        finally:
            _teardown_sqlalchemy_mock()

    @pytest.mark.asyncio
    async def test_bridge_db_circuit_breaker_recovers_open_to_closed(self) -> None:
        """DB circuit breaker transitions OPEN -> HALF_OPEN -> CLOSED on success."""
        from taipanstack.resilience.circuit_breaker import CircuitState

        breaker = CircuitBreaker(
            name="db-recover",
            failure_threshold=1,
            success_threshold=1,
            timeout=0.0,
        )
        breaker._record_failure(ConnectionError("down"))
        assert breaker.state is CircuitState.OPEN

        _setup_sqlalchemy_mock()
        try:
            with patch.object(db_mod, "_HAS_SQLALCHEMY", True):
                db = ResilientDatabase(engine=MagicMock(), circuit_breaker=breaker)
                result = await db.execute("SELECT 1")

            assert isinstance(result, Ok)
            assert breaker.state is CircuitState.CLOSED
        finally:
            _teardown_sqlalchemy_mock()

    @pytest.mark.asyncio
    async def test_bridge_redis_circuit_breaker_recovers_open_to_closed(self) -> None:
        """Redis circuit breaker transitions OPEN -> HALF_OPEN -> CLOSED on success."""
        from taipanstack.resilience.circuit_breaker import CircuitState

        breaker = CircuitBreaker(
            name="redis-recover",
            failure_threshold=1,
            success_threshold=1,
            timeout=0.0,
        )
        breaker._record_failure(ConnectionError("down"))
        assert breaker.state is CircuitState.OPEN

        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=b"ok")

        with patch.object(db_mod, "_HAS_REDIS", True):
            r = ResilientRedis(client=mock_client, circuit_breaker=breaker)
            result = await r.execute("GET", "key")

        assert isinstance(result, Ok)
        assert breaker.state is CircuitState.CLOSED

    @pytest.mark.asyncio
    async def test_bridge_db_execute_commit_false_skips_commit(self) -> None:
        """Passing commit=False skips session.commit()."""
        mock_session = _setup_sqlalchemy_mock()
        try:
            with patch.object(db_mod, "_HAS_SQLALCHEMY", True):
                db = ResilientDatabase(engine=MagicMock())
                result = await db.execute("SELECT 1", commit=False)

            assert isinstance(result, Ok)
            mock_session.commit.assert_not_awaited()
        finally:
            _teardown_sqlalchemy_mock()


@pytest.mark.asyncio
async def test_bridge_db_retry_aborts_when_circuit_breaker_opens() -> None:
    """DB retry loop stops immediately once circuit breaker opens on attempt 1."""
    from taipanstack.bridges.db_bridge import ResilientDatabase
    from taipanstack.resilience.circuit_breaker import CircuitBreakerError

    cb = CircuitBreaker(name="db-trip-mid-retry", failure_threshold=1, timeout=60.0)
    calls = 0

    mock_session = AsyncMock()

    async def fail_exec(*args: object, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        raise RuntimeError("db down")

    mock_session.execute = fail_exec
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)

    with (
        patch("taipanstack.bridges.db_bridge._HAS_SQLALCHEMY", True),
        patch(
            "taipanstack.bridges.db_bridge.AsyncSession",
            return_value=mock_session,
            create=True,
        ),
    ):
        db = ResilientDatabase(
            MagicMock(),
            circuit_breaker=cb,
            retry_config=RetryConfig(
                max_attempts=3, initial_delay=0.0, max_delay=0.0, jitter=False
            ),
            retryable_exceptions=(RuntimeError,),
        )
        result = await db.execute(MagicMock(), commit=False)

    assert isinstance(result, Err)
    assert isinstance(result.err_value, CircuitBreakerError)
    assert calls == 1


@pytest.mark.asyncio
async def test_bridge_db_retry_allows_half_open_probe_after_cooldown() -> None:
    """When CB timeout elapses before retry, DB attempt 2 probes in HALF_OPEN."""
    from taipanstack.bridges.db_bridge import ResilientDatabase
    from taipanstack.resilience.circuit_breaker import CircuitState

    cb = CircuitBreaker(
        name="db-half-open-retry",
        failure_threshold=1,
        success_threshold=1,
        timeout=0.0,
    )
    calls = 0

    mock_session = AsyncMock()

    async def flaky_exec(*args: object, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("transient db error")
        return "rows"

    mock_session.execute = flaky_exec
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)

    with (
        patch("taipanstack.bridges.db_bridge._HAS_SQLALCHEMY", True),
        patch(
            "taipanstack.bridges.db_bridge.AsyncSession",
            return_value=mock_session,
            create=True,
        ),
    ):
        db = ResilientDatabase(
            MagicMock(),
            circuit_breaker=cb,
            retry_config=RetryConfig(
                max_attempts=2, initial_delay=0.0, max_delay=0.0, jitter=False
            ),
            retryable_exceptions=(RuntimeError,),
        )
        result = await db.execute(MagicMock(), commit=False)

    assert isinstance(result, Ok)
    assert result.ok_value == "rows"
    assert calls == 2
    assert cb.state is CircuitState.CLOSED


@pytest.mark.asyncio
async def test_bridge_db_no_retry_on_commit_without_idempotent() -> None:
    """Non-idempotent writes (commit=True) are not retried automatically."""
    mock_session = _setup_sqlalchemy_mock()
    calls = 0

    async def fail_once(*a: object, **kw: object) -> MagicMock:
        nonlocal calls
        calls += 1
        raise ConnectionError("post-commit drop")

    mock_session.execute = fail_once
    try:
        with patch.object(db_mod, "_HAS_SQLALCHEMY", True):
            db = ResilientDatabase(
                engine=MagicMock(),
                retry_config=RetryConfig(
                    max_attempts=3, initial_delay=0.0, max_delay=0.0, jitter=False
                ),
            )
            result = await db.execute("INSERT INTO t VALUES (1)", commit=True)
        assert isinstance(result, Err)
        assert calls == 1
    finally:
        _teardown_sqlalchemy_mock()


@pytest.mark.asyncio
async def test_bridge_db_retries_commit_when_idempotent_true() -> None:
    """Idempotent writes (commit=True, idempotent=True) retry on transient errors."""
    mock_session = _setup_sqlalchemy_mock()
    calls = 0

    async def fail_then_ok(*a: object, **kw: object) -> MagicMock:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ConnectionError("transient")
        return MagicMock()

    mock_session.execute = fail_then_ok
    try:
        with patch.object(db_mod, "_HAS_SQLALCHEMY", True):
            db = ResilientDatabase(
                engine=MagicMock(),
                retry_config=RetryConfig(
                    max_attempts=2, initial_delay=0.0, max_delay=0.0, jitter=False
                ),
            )
            result = await db.execute(
                "INSERT INTO t VALUES (1) ON CONFLICT DO NOTHING",
                commit=True,
                idempotent=True,
            )
        assert isinstance(result, Ok)
        assert calls == 2
    finally:
        _teardown_sqlalchemy_mock()


@pytest.mark.asyncio
async def test_bridge_db_does_not_retry_non_retryable_exception() -> None:
    """Deterministic errors like ValueError are never retried even when commit=False."""
    mock_session = _setup_sqlalchemy_mock()
    calls = 0

    async def bad_query(*a: object, **kw: object) -> MagicMock:
        nonlocal calls
        calls += 1
        raise ValueError("syntax error")

    mock_session.execute = bad_query
    try:
        with patch.object(db_mod, "_HAS_SQLALCHEMY", True):
            db = ResilientDatabase(
                engine=MagicMock(),
                retry_config=RetryConfig(
                    max_attempts=3, initial_delay=0.0, max_delay=0.0, jitter=False
                ),
            )
            result = await db.execute("SELECT 1", commit=False)
        assert isinstance(result, Err)
        assert calls == 1
    finally:
        _teardown_sqlalchemy_mock()


@pytest.mark.asyncio
async def test_bridge_db_retries_sqlalchemy_operational_error_and_allows_custom_exceptions() -> (
    None
):
    """Default retryable_exceptions retries OperationalError and respects custom tuple."""

    class _FakeOperationalError(Exception):
        pass

    mock_session = _setup_sqlalchemy_mock()
    attempts = 0

    async def flaky_execute(*args: object, **kwargs: object) -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise _FakeOperationalError("lost connection")
        return "ok"

    mock_session.execute = flaky_execute
    try:
        with (
            patch.object(db_mod, "_HAS_SQLALCHEMY", True),
            patch.object(
                db_mod,
                "_DEFAULT_DB_RETRYABLE_EXCEPTIONS",
                (ConnectionError, TimeoutError, _FakeOperationalError),
            ),
        ):
            db = ResilientDatabase(
                engine=MagicMock(),
                retry_config=RetryConfig(
                    max_attempts=2, initial_delay=0.0, max_delay=0.0, jitter=False
                ),
            )
            res = await db.execute("SELECT 1", commit=False)
            assert isinstance(res, Ok)
            assert attempts == 2

            custom_db = ResilientDatabase(
                engine=MagicMock(),
                retry_config=RetryConfig(
                    max_attempts=2, initial_delay=0.0, max_delay=0.0, jitter=False
                ),
                retryable_exceptions=(RuntimeError,),
            )
            mock_session.execute = AsyncMock(side_effect=ConnectionError("ignored"))
            res2 = await custom_db.execute("SELECT 1", commit=False)
            assert isinstance(res2, Err)
            assert mock_session.execute.await_count == 1
    finally:
        _teardown_sqlalchemy_mock()


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_cmd", ["", "   ", "_private", "__class__", "bad-cmd"])
async def test_bridge_db_redis_rejects_invalid_command_without_tripping_breaker(
    bad_cmd: str,
) -> None:
    """Invalid or private Redis command names must fail closed without tripping breaker."""
    mock_client = MagicMock()
    breaker = CircuitBreaker(failure_threshold=1)
    with patch("taipanstack.bridges.db_bridge._HAS_REDIS", True):
        r = ResilientRedis(client=mock_client, circuit_breaker=breaker)
        result = await r.execute(bad_cmd)
    assert isinstance(result, Err)
    assert isinstance(result.err_value, ValueError)
    assert breaker.failure_count == 0


@pytest.mark.asyncio
async def test_bridge_db_redis_rejects_non_callable_attribute_without_tripping_breaker() -> (
    None
):
    """Non-callable attributes on Redis client must fail without tripping breaker."""
    mock_client = MagicMock()
    mock_client.connection_pool = "not-callable"
    breaker = CircuitBreaker(failure_threshold=1)
    with patch("taipanstack.bridges.db_bridge._HAS_REDIS", True):
        r = ResilientRedis(client=mock_client, circuit_breaker=breaker)
        result = await r.execute("connection_pool")
    assert isinstance(result, Err)
    assert isinstance(result.err_value, ValueError)
    assert breaker.failure_count == 0
