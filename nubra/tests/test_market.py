"""Trading-session time arithmetic, with an injected clock."""

from __future__ import annotations

import datetime as dt

from nubra_capture.market import (
    IST,
    fetch_window,
    is_past,
    iso_utc,
    seconds_until_open,
)

DAY = dt.date(2026, 5, 7)


def at(hour: int, minute: int) -> dt.datetime:
    return dt.datetime(2026, 5, 7, hour, minute, tzinfo=IST)


class TestFetchWindow:
    def test_none_before_the_open(self) -> None:
        assert fetch_window(DAY, now=at(9, 0)) is None

    def test_starts_at_open_and_ends_now_during_session(self) -> None:
        start, end = fetch_window(DAY, now=at(11, 30))

        # 09:15 IST == 03:45 UTC; 11:30 IST == 06:00 UTC.
        assert start == "2026-05-07T03:45:00.000Z"
        assert end == "2026-05-07T06:00:00.000Z"

    def test_clamps_the_end_to_the_close(self) -> None:
        _, end = fetch_window(DAY, now=at(17, 0))

        # After 15:30 IST (10:00 UTC) the end stops at the close, not "now".
        assert end == "2026-05-07T10:00:00.000Z"

    def test_open_boundary_is_inclusive(self) -> None:
        assert fetch_window(DAY, now=at(9, 15)) is not None


class TestSecondsUntilOpen:
    def test_counts_down_before_the_open(self) -> None:
        assert seconds_until_open(DAY, now=at(9, 0)) == 15 * 60

    def test_zero_once_open(self) -> None:
        assert seconds_until_open(DAY, now=at(9, 15)) == 0
        assert seconds_until_open(DAY, now=at(12, 0)) == 0

    def test_rounds_up_a_partial_second(self) -> None:
        now = dt.datetime(2026, 5, 7, 9, 14, 59, 500_000, tzinfo=IST)

        assert seconds_until_open(DAY, now=now) == 1


class TestIsPast:
    def test_before_and_after_the_stop_time(self) -> None:
        assert is_past(dt.time(15, 32), now=at(15, 31)) is False
        assert is_past(dt.time(15, 32), now=at(15, 32)) is True
        assert is_past(dt.time(15, 32), now=at(15, 40)) is True


def test_iso_utc_converts_from_ist() -> None:
    assert iso_utc(at(9, 15)) == "2026-05-07T03:45:00.000Z"
