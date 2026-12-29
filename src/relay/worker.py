"""Async background notification dispatcher with bounded retries and dead-letter queue."""

import asyncio
from dataclasses import dataclass, field
from typing import Awaitable, Callable


@dataclass(frozen=True)
class DispatchJob:
    incident_id: int
    event_type: str
    payload: dict[str, str | float | int | None]


@dataclass
class DispatchStats:
    delivered: int = 0
    retried: int = 0
    dead_lettered: int = 0
    dead_letters: list[DispatchJob] = field(default_factory=list)


class AsyncRetryDispatcher:
    """Processes incident dispatch jobs asynchronously with exponential backoff and DLQ."""

    def __init__(self, max_retries: int = 2, base_delay_s: float = 0.005) -> None:
        self.max_retries = max_retries
        self.base_delay_s = base_delay_s
        self.stats = DispatchStats()

    async def dispatch_with_retry(
        self,
        job: DispatchJob,
        sender: Callable[[DispatchJob], Awaitable[None]],
    ) -> bool:
        """Attempt delivery up to max_retries+1 times; route permanent failures to DLQ."""
        for attempt in range(self.max_retries + 1):
            try:
                await sender(job)
                self.stats.delivered += 1
                return True
            except Exception:
                if attempt < self.max_retries:
                    self.stats.retried += 1
                    await asyncio.sleep(self.base_delay_s * (2**attempt))
                else:
                    self.stats.dead_lettered += 1
                    self.stats.dead_letters.append(job)
        return False
