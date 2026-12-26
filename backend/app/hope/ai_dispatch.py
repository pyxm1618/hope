"""Keep slow AI calls and their waiters off the HTTP worker thread budget."""
from collections.abc import Callable
from typing import TypeVar

import anyio

QUEUE_SECONDS = 12
T = TypeVar("T")


class AIDispatch:
    def __init__(self, concurrency: int):
        # At most one extra wave waits. Neither the queue nor the running calls
        # use the default limiter shared by login and payment notifications.
        self.admission = anyio.CapacityLimiter(2 * concurrency)
        self.slots = anyio.CapacityLimiter(concurrency)
        self.threads = anyio.CapacityLimiter(concurrency)
        self.busy_checks = anyio.CapacityLimiter(4)

    async def run(self, operation: Callable[[bool], T]) -> T:
        # A busy request still needs ownership, replay and draft checks. The
        # service must not start a provider call or charge quota in that case.
        try:
            self.admission.acquire_nowait()
        except anyio.WouldBlock:
            return await anyio.to_thread.run_sync(operation, False, limiter=self.busy_checks)
        try:
            # Only the wait has a deadline. Never time out the ledger write.
            with anyio.move_on_after(QUEUE_SECONDS) as wait:
                await self.slots.acquire()
            if not wait.cancelled_caught:
                try:
                    return await anyio.to_thread.run_sync(operation, True, limiter=self.threads)
                finally:
                    self.slots.release()
        finally:
            self.admission.release()
        return await anyio.to_thread.run_sync(operation, False, limiter=self.busy_checks)
