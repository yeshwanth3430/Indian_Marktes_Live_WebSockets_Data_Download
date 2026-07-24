"""The sliding-window rate limiter, driven by a fake clock."""

from __future__ import annotations

import pytest

from nubra_capture.ratelimit import RateLimiter


class FakeClock:
    """A controllable monotonic clock; sleeping advances it."""

    def __init__(self) -> None:
        self.t = 0.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


def make(max_calls: int, period: float = 60.0) -> tuple[RateLimiter, FakeClock]:
    clock = FakeClock()
    limiter = RateLimiter(max_calls, period, clock=clock.time, sleep=clock.sleep)
    return limiter, clock


def test_allows_up_to_the_limit_without_sleeping() -> None:
    limiter, clock = make(3)

    for _ in range(3):
        limiter.acquire()

    assert clock.sleeps == []


def test_blocks_the_call_that_would_exceed_the_limit() -> None:
    limiter, clock = make(3, period=60.0)

    for _ in range(4):  # the 4th must wait for the window to roll
        limiter.acquire()

    assert len(clock.sleeps) == 1
    assert clock.sleeps[0] == pytest.approx(60.05, abs=0.01)


def test_window_slides_so_calls_resume_after_the_period() -> None:
    limiter, clock = make(2, period=10.0)

    limiter.acquire()  # t=0
    limiter.acquire()  # t=0
    clock.t = 11.0  # both fall out of the 10s window
    limiter.acquire()  # should not sleep

    assert clock.sleeps == []


def test_rejects_a_nonsensical_limit() -> None:
    with pytest.raises(ValueError, match="max_calls"):
        RateLimiter(0)


def test_len_reports_calls_currently_in_window() -> None:
    limiter, clock = make(5, period=10.0)

    limiter.acquire()
    limiter.acquire()
    assert len(limiter) == 2

    clock.t = 20.0
    assert len(limiter) == 0
