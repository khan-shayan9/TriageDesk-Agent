"""Service-wide spend and abuse controls for model calls (README: "Cost controls").

- At most MAX_CONCURRENT_RUNS agent runs at once; extra requests wait briefly for a slot.
- At most DAILY_MODEL_CALL_LIMIT model calls per UTC day, across all callers.

In memory, for the single worker; the counter resets on restart. When a limit is hit
the API still answers with a typed ArenaResponse, never an unstructured error.
"""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone


class ServiceBusy(Exception):
    """No run slot became free within the queue time."""


class RunLimiter:
    def __init__(self, max_concurrent: int, daily_model_calls: int, queue_seconds: float = 20):
        self._slots = asyncio.Semaphore(max_concurrent)
        self.daily_model_calls = daily_model_calls
        self.queue_seconds = queue_seconds
        self._day, self.calls_today = self._today(), 0

    @staticmethod
    def _today():
        return datetime.now(timezone.utc).date()

    def daily_budget_left(self) -> bool:
        if self._today() != self._day:  # a new UTC day starts a new budget
            self._day, self.calls_today = self._today(), 0
        return self.calls_today < self.daily_model_calls

    def record(self, model_calls: int) -> None:
        self.calls_today += model_calls

    @asynccontextmanager
    async def slot(self):
        try:
            await asyncio.wait_for(self._slots.acquire(), timeout=self.queue_seconds)
        except TimeoutError as exc:
            raise ServiceBusy from exc
        try:
            yield
        finally:
            self._slots.release()
