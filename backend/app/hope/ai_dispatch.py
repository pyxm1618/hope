"""Bound slow AI work separately from login and payment notifications."""
from collections.abc import Callable
from secrets import randbelow
from threading import Lock
from time import monotonic, sleep
from typing import TypeVar

import anyio

QUEUE_SECONDS = 24
MAX_STARTS_PER_SECOND = 20
T = TypeVar("T")


class ModelPacer:
    """One monotonic start clock shared by new turns, rewrites and guide retries."""

    def __init__(self):
        self._lock = Lock()
        self._next = 0.0
        self._recover_from = 0.0
        self._rate = MAX_STARTS_PER_SECOND

    def _current_rate(self, now: float) -> float:
        return min(MAX_STARTS_PER_SECOND, self._rate + max(0.0, now - self._recover_from))

    def claim(self) -> float:
        """Claim one start or return the wait until the next opportunity."""
        with self._lock:
            now = monotonic()
            if now < self._next:
                return self._next - now
            self._next = now + 1 / self._current_rate(now)
            return 0.0

    def throttle(self, retry_after: int = 0) -> None:
        with self._lock:
            now = monotonic()
            # One reduction for a wave of simultaneous refusals.
            if now >= self._recover_from:
                self._rate = max(2.0, self._current_rate(now) / 2)
            self._recover_from = max(self._recover_from, now + max(1, retry_after))
            self._next = max(self._next, self._recover_from)

    def wait_retry(self, retry_after: int) -> bool:
        """Called only on an AI worker, outside any database transaction."""
        if retry_after >= 4:
            return False
        deadline = monotonic() + 4
        sleep(max(retry_after, 0.25 + randbelow(500) / 1000))
        while monotonic() < deadline:
            delay = self.claim()
            if not delay:
                return True
            if monotonic() + delay >= deadline:
                break
            sleep(delay)
        return False


class AIDispatch:
    def __init__(self, concurrency: int, pacer: ModelPacer | None = None):
        self.pacer = pacer or ModelPacer()
        self.admission = anyio.CapacityLimiter(200)
        self.slots = anyio.CapacityLimiter(concurrency)
        self.threads = anyio.CapacityLimiter(concurrency)
        self.busy_checks = anyio.CapacityLimiter(4)

    async def run(self, operation: Callable[[bool], T]) -> T:
        # Even when busy the service must check ownership, replay and draft state.
        try:
            self.admission.acquire_nowait()
        except anyio.WouldBlock:
            return await anyio.to_thread.run_sync(operation, False, limiter=self.busy_checks)

        acquired = False
        try:
            # Wait before opening a transaction or reserving an attempt. A
            # started call must finish its receipt even after the queue deadline.
            with anyio.move_on_after(QUEUE_SECONDS) as wait:
                await self.slots.acquire()
                acquired = True
                while delay := self.pacer.claim():
                    await anyio.sleep(delay)
            if not wait.cancelled_caught:
                return await anyio.to_thread.run_sync(operation, True, limiter=self.threads)
        finally:
            if acquired:
                self.slots.release()
            self.admission.release()
        return await anyio.to_thread.run_sync(operation, False, limiter=self.busy_checks)
