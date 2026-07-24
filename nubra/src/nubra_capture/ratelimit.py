"""A sliding-window rate limiter.

Nubra caps requests at roughly 60/minute; this bounds calls to a configured
ceiling in any 60-second window. The monotonic clock is injectable so the
throttling logic can be tested without real sleeps.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Callable

log = logging.getLogger(__name__)


class RateLimiter:
    """At most ``max_calls`` acquisitions in any ``period`` seconds."""

    def __init__(
        self,
        max_calls: int,
        period: float = 60.0,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if max_calls < 1:
            raise ValueError("max_calls must be >= 1")
        self._max_calls = max_calls
        self._period = period
        self._clock = clock
        self._sleep = sleep
        self._calls: deque[float] = deque()

    def acquire(self) -> None:
        """Block until a call is permitted, then record it.

        Iterative rather than recursive: a long stall must not risk a deep
        recursion, and the loop re-checks the window after every sleep.
        """
        while True:
            now = self._clock()
            self._evict(now)
            if len(self._calls) < self._max_calls:
                self._calls.append(now)
                return
            wait = self._period - (now - self._calls[0]) + 0.05
            if wait > 0:
                log.debug("rate limit reached — sleeping %.2fs", wait)
                self._sleep(wait)

    def _evict(self, now: float) -> None:
        window_start = now - self._period
        while self._calls and self._calls[0] <= window_start:
            self._calls.popleft()

    def __len__(self) -> int:
        """Calls currently inside the window (evicting stale ones first)."""
        self._evict(self._clock())
        return len(self._calls)
