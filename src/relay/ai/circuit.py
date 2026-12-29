"""Circuit-breaker state machine protecting upstream inference calls with deterministic fallback."""

import time
from enum import Enum
from threading import Lock
from typing import Callable, TypeVar

T = TypeVar("T")


class BreakerState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    """Thread-safe circuit breaker (CLOSED -> OPEN -> HALF_OPEN) for AI provider calls."""

    def __init__(self, failure_threshold: int = 3, recovery_timeout_s: float = 30.0) -> None:
        self.failure_threshold = failure_threshold
        self.recovery_timeout_s = recovery_timeout_s
        self.state = BreakerState.CLOSED
        self.failure_count = 0
        self.opened_at: float | None = None
        self.fallback_count = 0
        self._lock = Lock()

    def current_state(self) -> BreakerState:
        with self._lock:
            if (
                self.state == BreakerState.OPEN
                and self.opened_at is not None
                and (time.monotonic() - self.opened_at) >= self.recovery_timeout_s
            ):
                self.state = BreakerState.HALF_OPEN
            return self.state

    def execute(self, primary_fn: Callable[[], T], fallback_fn: Callable[[], T]) -> tuple[T, bool]:
        """Run primary_fn when circuit permits; transparently execute fallback_fn on failure/open."""
        state = self.current_state()
        if state == BreakerState.OPEN:
            with self._lock:
                self.fallback_count += 1
            return fallback_fn(), True

        try:
            result = primary_fn()
            with self._lock:
                self.failure_count = 0
                self.state = BreakerState.CLOSED
                self.opened_at = None
            return result, False
        except Exception:
            with self._lock:
                self.failure_count += 1
                self.fallback_count += 1
                if self.failure_count >= self.failure_threshold:
                    self.state = BreakerState.OPEN
                    self.opened_at = time.monotonic()
            return fallback_fn(), True
