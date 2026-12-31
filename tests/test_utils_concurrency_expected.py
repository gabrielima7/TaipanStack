"""Tests for concurrency utilities."""

import asyncio
import time

import pytest

from taipanstack.core.result import Result
from taipanstack.utils.concurrency import OverloadError, limit_concurrency


class TestConcurrencyLimiter:
    """Tests for the bulkheading concurrency limiter."""

    def test_utils_concurrency_invalid_initialization(self) -> None:
        """Test invalid args to limit_concurrency."""
        with pytest.raises(ValueError, match="must be > 0"):
            limit_concurrency(max_tasks=0)
        with pytest.raises(
            ValueError, match="timeout must be a finite non-negative number"
        ):
            limit_concurrency(max_tasks=1, timeout=-1.0)

    def test_utils_concurrency_sync_limit_concurrency_no_timeout_success(
        self,
    ) -> None:
        """Test sync limit_concurrency with no timeout."""

        @limit_concurrency(max_tasks=1)
        def process() -> int:
            return 42

        res = process()
        assert res.is_ok()
        assert res.ok_value == 42

    def test_utils_concurrency_sync_limit_concurrency_timeout_success(
        self,
    ) -> None:
        """Test sync limit_concurrency with timeout."""

        @limit_concurrency(max_tasks=1, timeout=0.1)
        def process() -> int:
            return 42

        res = process()
        assert res.is_ok()
        assert res.ok_value == 42

    def test_utils_concurrency_sync_limit_concurrency_no_timeout_failure(
        self,
    ) -> None:
        """Test sync limit_concurrency blocking immediately (no timeout)."""
        import threading

        start_event = threading.Event()

        @limit_concurrency(max_tasks=1)
        def slow_process() -> str:
            start_event.set()
            time.sleep(0.1)
            return "done"

        # Start a thread that holds the lock
        t = threading.Thread(target=slow_process)
        t.start()

        # Wait for the thread to actually enter slow_process and acquire the semaphore
        if not start_event.wait(timeout=2.0):
            pytest.fail("Thread failed to start in time")

        # This should fail immediately because max_tasks is 1 and no timeout is set
        res = slow_process()

        # Then we wait for thread to finish
        t.join()

        assert res.is_err()
        assert isinstance(res.err_value, OverloadError)

    def test_utils_concurrency_sync_limit_concurrency_with_timeout_failure(
        self,
    ) -> None:
        """Test sync limit_concurrency blocking and failing after timeout."""
        import threading

        start_event = threading.Event()
        finish_event = threading.Event()

        @limit_concurrency(max_tasks=1, timeout=0.05)
        def slow_process() -> str:
            start_event.set()
            finish_event.wait(timeout=2.0)
            return "done"

        t = threading.Thread(target=slow_process)
        t.start()

        # Wait for the thread to actually enter slow_process and acquire the semaphore
        if not start_event.wait(timeout=2.0):
            pytest.fail("Thread failed to start in time")

        res = slow_process()
        finish_event.set()
        t.join()

        assert res.is_err()
        assert isinstance(res.err_value, OverloadError)

    @pytest.mark.asyncio
    async def test_utils_concurrency_async_limit_concurrency_no_timeout_success(
        self,
    ) -> None:
        """Test async limit_concurrency without timeout."""

        @limit_concurrency(max_tasks=1)
        async def fetch_data() -> str:
            return "async data"

        res = await fetch_data()
        assert res.is_ok()
        assert res.ok_value == "async data"

    @pytest.mark.asyncio
    async def test_utils_concurrency_async_limit_concurrency_timeout_success(
        self,
    ) -> None:
        """Test async limit_concurrency with timeout."""

        @limit_concurrency(max_tasks=1, timeout=0.1)
        async def fetch_data() -> str:
            return "async data"

        res = await fetch_data()
        assert res.is_ok()
        assert res.ok_value == "async data"

    @pytest.mark.asyncio
    async def test_utils_concurrency_async_limit_concurrency_no_timeout_failure(
        self,
    ) -> None:
        """Test async limit_concurrency failure without timeout."""
        started_event = asyncio.Event()

        @limit_concurrency(max_tasks=1)
        async def slow_fetch() -> str:
            started_event.set()
            await asyncio.sleep(0.1)
            return "done"

        # Start a task that holds the semaphore
        task = asyncio.create_task(slow_fetch())

        # Wait for the task to actually start and acquire the lock
        await asyncio.wait_for(started_event.wait(), timeout=2.0)

        # This should fail immediately since the lock is held
        res = await slow_fetch()
        await task

        assert res.is_err()
        assert isinstance(res.err_value, OverloadError)

    @pytest.mark.asyncio
    async def test_utils_concurrency_async_limit_concurrency_with_timeout_failure(
        self,
    ) -> None:
        """Test async limit_concurrency failure with timeout."""
        started_event = asyncio.Event()

        @limit_concurrency(max_tasks=1, timeout=0.05)
        async def slow_fetch() -> str:
            started_event.set()
            await asyncio.sleep(0.2)
            return "done"

        task = asyncio.create_task(slow_fetch())

        # Wait definitively for task to start
        await asyncio.wait_for(started_event.wait(), timeout=2.0)

        res = await slow_fetch()
        await task

        assert res.is_err()
        assert isinstance(res.err_value, OverloadError)

    def test_utils_concurrency_rejects_bool_and_overflow_args(self) -> None:
        """Test bool and overflowing int args raise ValueError."""
        with pytest.raises(ValueError, match="must be > 0"):
            limit_concurrency(True)
        with pytest.raises(ValueError, match="must be > 0"):
            limit_concurrency(False)
        with pytest.raises(
            ValueError, match="timeout must be a finite non-negative number"
        ):
            limit_concurrency(1, timeout=True)
        with pytest.raises(
            ValueError, match="timeout must be a finite non-negative number"
        ):
            limit_concurrency(1, timeout=False)
        with pytest.raises(
            ValueError, match="timeout must be a finite non-negative number"
        ):
            limit_concurrency(1, timeout=10**400)

    def test_utils_concurrency_async_works_across_event_loops(self) -> None:
        """Test decorated async function works across separate event loops."""

        @limit_concurrency(max_tasks=1, timeout=0.05)
        async def slow_fetch(started: asyncio.Event | None = None) -> str:
            if started is not None:
                started.set()
                await asyncio.sleep(0.2)
            return "ok"

        first = asyncio.run(slow_fetch())
        assert first.is_ok()
        assert first.ok_value == "ok"

        async def run_second_loop() -> tuple[
            Result[str, OverloadError], Result[str, OverloadError]
        ]:
            started = asyncio.Event()
            task = asyncio.create_task(slow_fetch(started))
            await asyncio.wait_for(started.wait(), timeout=2.0)
            second = await slow_fetch()
            first_in_loop = await task
            return first_in_loop, second

        res_ok, res_err = asyncio.run(run_second_loop())
        assert res_ok.is_ok()
        assert res_ok.ok_value == "ok"
        assert res_err.is_err()
        assert isinstance(res_err.err_value, OverloadError)
