"""Tests for the resilience module."""

import asyncio
import time

import pytest

from taipanstack.core.result import Err, Ok, Result
from taipanstack.resilience.resilience import fallback, timeout


def test_utils_resilience_fallback_sync() -> None:
    """Test standard fallback."""

    @fallback(fallback_value="safe")
    def sync_fail(should_fail: bool) -> Result[str, ValueError]:
        if should_fail:
            return Err(ValueError("oops"))
        return Ok("success")

    assert sync_fail(True) == Ok("safe")
    assert sync_fail(False) == Ok("success")

    @fallback(fallback_value="safe", exceptions=(RuntimeError,))
    def sync_raise() -> Result[str, ValueError]:
        raise RuntimeError("crashed")

    assert sync_raise() == Ok("safe")

    @fallback(fallback_value="safe", exceptions=(RuntimeError,))
    def sync_raise_unhandled() -> Result[str, ValueError]:
        raise ValueError("unhandled")

    with pytest.raises(ValueError, match="unhandled"):
        sync_raise_unhandled()


def test_utils_resilience_fallback_sync_unreachable() -> None:
    """Test fallback sync unreachable logic."""

    @fallback(fallback_value="safe")
    def bad_sync() -> Result[str, ValueError]:
        return "not-a-result"  # type: ignore

    res = bad_sync()
    assert res.is_err()
    assert isinstance(res.err_value, RuntimeError)
    assert str(res.err_value) == "Unreachable"


@pytest.mark.asyncio
async def test_utils_resilience_fallback_async_unreachable_expected() -> None:
    """Test fallback async unreachable logic."""

    @fallback(fallback_value="safe")
    async def bad_async() -> Result[str, ValueError]:
        return "not-a-result"  # type: ignore

    res = await bad_async()
    assert res.is_err()
    assert isinstance(res.err_value, RuntimeError)
    assert str(res.err_value) == "Unreachable"


@pytest.mark.asyncio
async def test_utils_resilience_fallback_async_expected() -> None:
    """Test async fallback."""

    @fallback(fallback_value="safe_async")
    async def async_fail(should_fail: bool) -> Result[str, ValueError]:
        await asyncio.sleep(0.01)
        if should_fail:
            return Err(ValueError("oops"))
        return Ok("success")

    assert await async_fail(True) == Ok("safe_async")
    assert await async_fail(False) == Ok("success")

    @fallback(fallback_value="safe_async", exceptions=(RuntimeError,))
    async def async_raise() -> Result[str, ValueError]:
        raise RuntimeError("crashed")

    assert await async_raise() == Ok("safe_async")

    @fallback(fallback_value="safe_async", exceptions=(ValueError,))
    async def async_raise_handled() -> Result[str, ValueError]:
        raise ValueError("crashed")

    assert await async_raise_handled() == Ok("safe_async")


def test_utils_resilience_timeout_sync() -> None:
    """Test standard timeout."""

    @timeout(0.2)
    def sync_sleep(delay: float) -> Result[str, Exception]:
        time.sleep(delay)
        return Ok("done")

    res_ok = sync_sleep(0.01)
    assert res_ok == Ok("done")

    res_err = sync_sleep(0.5)
    assert isinstance(res_err, Err)
    res_err_instance = res_err.err_value
    assert isinstance(res_err_instance, TimeoutError)

    # Test exception propagation
    @timeout(0.2)
    def sync_raise() -> Result[str, ValueError]:
        raise ValueError("crashed")

    with pytest.raises(ValueError, match="crashed"):
        sync_raise()


@pytest.mark.asyncio
async def test_utils_resilience_timeout_async_expected() -> None:
    """Test async timeout."""

    @timeout(0.2)
    async def async_sleep(delay: float) -> Result[str, Exception]:
        await asyncio.sleep(delay)
        return Ok("done")

    res_ok = await async_sleep(0.01)
    assert res_ok == Ok("done")

    res_err = await async_sleep(0.5)
    assert isinstance(res_err, Err)
    res_err_instance = res_err.err_value
    assert isinstance(res_err_instance, TimeoutError)


@pytest.mark.asyncio
async def test_timeout_async_propagates_normal_app_exception() -> None:
    @timeout(1.0)
    async def failing_async() -> Ok[str]:
        raise ValueError("app boom")

    with pytest.raises(ValueError, match="app boom"):
        await failing_async()


def test_timeout_sync_uses_bounded_daemon_thread() -> None:
    import threading
    from unittest import mock

    from taipanstack.resilience import resilience as res_mod

    thread_info: list[tuple[str, bool]] = []

    @timeout(1.0)
    def record_thread() -> Ok[str]:
        cur = threading.current_thread()
        thread_info.append((cur.name, cur.daemon))
        return Ok("ok")

    assert record_thread() == Ok("ok")
    assert thread_info[-1][0].startswith("taipan-timeout")
    assert thread_info[-1][1] is True
    assert res_mod._TIMEOUT_MAX_THREADS <= 32

    # Verify fail-fast when semaphore is saturated
    saturated = threading.BoundedSemaphore(1)
    assert saturated.acquire(blocking=False)
    with mock.patch.object(res_mod, "_TIMEOUT_THREAD_SEMAPHORE", saturated):
        res = record_thread()
        assert isinstance(res, Err)
        assert isinstance(res.unwrap_err(), RuntimeError)
        assert "Thread exhaustion: Thread pool saturated" in str(res.unwrap_err())


@pytest.mark.asyncio
async def test_timeout_async_propagates_runtime_and_os_errors() -> None:
    @timeout(1.0)
    async def raise_runtime() -> Ok[str]:
        raise RuntimeError("user async runtime boom")

    @timeout(1.0)
    async def raise_os() -> Ok[str]:
        raise OSError("user async os boom")

    with pytest.raises(RuntimeError, match="user async runtime boom"):
        await raise_runtime()

    with pytest.raises(OSError, match="user async os boom"):
        await raise_os()
