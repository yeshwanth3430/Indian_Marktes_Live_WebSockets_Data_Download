"""Nubra symbol grammar and expiry classification.

Pure functions over dates and strings — no SDK, no I/O — so the symbol grammar,
which decides exactly what gets fetched, is directly testable. This grammar must
stay identical to the wider pipeline's; a mismatch here silently fetches the
wrong contracts.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable

#: Month code for monthly (futures and monthly-expiry) symbols.
MONTHS: dict[int, str] = {
    1: "JAN",
    2: "FEB",
    3: "MAR",
    4: "APR",
    5: "MAY",
    6: "JUN",
    7: "JUL",
    8: "AUG",
    9: "SEP",
    10: "OCT",
    11: "NOV",
    12: "DEC",
}

#: Month code for weekly-expiry option symbols (Oct/Nov/Dec use letters).
WEEKLY_MONTH: dict[int, str] = {
    1: "1",
    2: "2",
    3: "3",
    4: "4",
    5: "5",
    6: "6",
    7: "7",
    8: "8",
    9: "9",
    10: "O",
    11: "N",
    12: "D",
}

OPTION_TYPES = ("CE", "PE")


def parse_expiry(value: object) -> dt.date | None:
    """Parse an ``all_expiries`` entry into a date.

    Nubra returns expiries inconsistently: ``YYYYMMDD``, ``YYYY-MM-DD``, or an
    epoch in seconds or milliseconds. Anything unrecognised yields ``None`` so a
    single malformed entry never aborts universe discovery.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None

    if "-" in text:
        try:
            return dt.datetime.strptime(text[:10], "%Y-%m-%d").date()
        except ValueError:
            return None

    if text.isdigit():
        if len(text) == 8:
            try:
                return dt.datetime.strptime(text, "%Y%m%d").date()
            except ValueError:
                return None
        epoch = int(text)
        if epoch > 10_000_000_000:  # milliseconds
            epoch //= 1000
        try:
            return dt.datetime.fromtimestamp(epoch, tz=dt.UTC).date()
        except (ValueError, OSError, OverflowError):
            return None

    return None


def is_monthly(expiry: dt.date, all_expiries: Iterable[dt.date]) -> bool:
    """True if ``expiry`` is the last expiry within its own calendar month.

    That is the convention Nubra uses to distinguish monthly contracts (which
    take the ``JAN``-style code) from weeklies (which take the numeric code).
    """
    same_month = [e for e in all_expiries if e.year == expiry.year and e.month == expiry.month]
    return bool(same_month) and expiry == max(same_month)


def _format_strike(strike: object) -> str:
    """Render a strike without a trailing ``.0`` when it is a whole number."""
    try:
        value = float(strike)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return str(strike)
    return str(int(value)) if value.is_integer() else str(value)


def build_symbol(
    underlying: str,
    expiry: dt.date,
    strike: object,
    instrument_type: str,
    *,
    weekly: bool,
) -> str:
    """Build a Nubra instrument symbol.

    Futures ignore strike and weekly; options append the strike and CE/PE, using
    the weekly or monthly month code according to ``weekly``.
    """
    yy = f"{expiry.year % 100:02d}"
    it = (instrument_type or "").upper()

    if it == "FUT":
        return f"{underlying}{yy}{MONTHS[expiry.month]}FUT"

    strike_str = _format_strike(strike)
    if weekly:
        return f"{underlying}{yy}{WEEKLY_MONTH[expiry.month]}{expiry.day:02d}{strike_str}{it}"
    return f"{underlying}{yy}{MONTHS[expiry.month]}{strike_str}{it}"
