"""NSE trading-session time arithmetic, in IST.

All wall-clock reasoning about the trading day lives here, keyed on IST, so the
capture loop never does timezone maths inline. ``now`` is injectable throughout,
which is what makes the window logic testable without waiting for a real clock.
"""

from __future__ import annotations

import datetime as dt

IST = dt.timezone(dt.timedelta(hours=5, minutes=30), name="IST")

#: Regular NSE session, IST.
MARKET_OPEN = dt.time(9, 15)
MARKET_CLOSE = dt.time(15, 30)


def now_ist() -> dt.datetime:
    return dt.datetime.now(IST)


def market_open_at(day: dt.date) -> dt.datetime:
    return dt.datetime.combine(day, MARKET_OPEN, tzinfo=IST)


def market_close_at(day: dt.date) -> dt.datetime:
    return dt.datetime.combine(day, MARKET_CLOSE, tzinfo=IST)


def iso_utc(moment: dt.datetime) -> str:
    """Format an aware datetime as the millisecond UTC ISO string Nubra expects."""
    return moment.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def fetch_window(day: dt.date, *, now: dt.datetime | None = None) -> tuple[str, str] | None:
    """The ``(start, end)`` UTC ISO pair covering the session so far.

    ``None`` before the open — there is nothing to fetch yet. After the close the
    window is clamped to the close, so a late run does not request future time.
    """
    current = now or now_ist()
    open_at = market_open_at(day)
    if current < open_at:
        return None
    end = min(current, market_close_at(day))
    return iso_utc(open_at), iso_utc(end)


def seconds_until_open(day: dt.date, *, now: dt.datetime | None = None) -> int:
    """Whole seconds until the open, or 0 if the market is already open/past."""
    current = now or now_ist()
    remaining = (market_open_at(day) - current).total_seconds()
    return max(0, int(remaining + 0.999))  # round up without importing math


def is_past(stop: dt.time, *, now: dt.datetime | None = None) -> bool:
    """True once the IST wall clock has reached ``stop``."""
    current = now or now_ist()
    return current.timetz().replace(tzinfo=None) >= stop
