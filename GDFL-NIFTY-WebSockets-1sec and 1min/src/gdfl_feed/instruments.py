"""Turning the GDFL instrument master into a concrete option chain to subscribe.

Pure functions over plain dicts: no I/O, no globals, so the selection rules that
decide what gets recorded are directly testable.
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Any

from .models import OptionMeta
from .protocol import EXPIRY_FORMAT

log = logging.getLogger(__name__)

OPTION_TYPES = ("CE", "PE")


def parse_expiry(value: str) -> date | None:
    """Parse a GDFL expiry (``07May2026``); ``None`` if it is not one."""
    text = (value or "").strip()
    if not text:
        return None
    try:
        return datetime.strptime(text, EXPIRY_FORMAT).date()
    except ValueError:
        return None


def available_expiries(instruments: list[dict[str, Any]]) -> list[date]:
    """Every distinct parseable expiry in the master, ascending."""
    return sorted({exp for inst in instruments if (exp := parse_expiry(inst.get("Expiry", "")))})


def select_expiry(
    instruments: list[dict[str, Any]],
    *,
    requested: date | None = None,
    today: date | None = None,
) -> date | None:
    """Resolve the expiry to trade.

    An explicit ``requested`` expiry is honoured only if the master actually
    lists it — otherwise we fall back to the nearest non-expired one and say so,
    rather than silently recording nothing.
    """
    reference = today or date.today()
    expiries = available_expiries(instruments)
    if not expiries:
        return None

    if requested is not None:
        if requested in expiries:
            return requested
        log.warning(
            "requested expiry %s is not in the instrument master; falling back to nearest",
            requested.isoformat(),
        )

    upcoming = [exp for exp in expiries if exp >= reference]
    if upcoming:
        return upcoming[0]

    log.warning("every listed expiry is in the past; using the latest, %s", expiries[-1])
    return expiries[-1]


def strike_window(center: float, radius: float, step: float) -> tuple[float, float]:
    """Strike bounds around ``center``, snapped outward to the strike grid."""
    if step <= 0:
        raise ValueError("step must be positive")
    low = round((center - radius) / step) * step
    high = round((center + radius) / step) * step
    return (low, high)


def chain_median_strike(instruments: list[dict[str, Any]], expiry: date) -> float | None:
    """Median listed strike for ``expiry``.

    Used to centre the window when the spot level is unavailable (pre-open, or
    an index the subscription does not cover); exchanges list strikes roughly
    symmetrically around the money, so the median is a serviceable proxy.
    """
    strikes = sorted(
        strike
        for inst in instruments
        if parse_expiry(inst.get("Expiry", "")) == expiry
        and (inst.get("OptionType", "") or "").strip().upper() in OPTION_TYPES
        and (strike := _strike_of(inst)) > 0
    )
    return strikes[len(strikes) // 2] if strikes else None


def _strike_of(instrument: dict[str, Any]) -> float:
    try:
        return float(instrument.get("StrikePrice", 0) or 0)
    except (TypeError, ValueError):
        return 0.0


def select_chain(
    instruments: list[dict[str, Any]],
    *,
    expiry: date,
    center: float | None,
    radius: float,
    step: float,
    max_symbols: int,
    exchange: str,
) -> list[OptionMeta]:
    """Pick the contracts to subscribe to for ``expiry``.

    When more contracts qualify than ``max_symbols`` allows, the ones nearest the
    money are kept — those carry the liquidity worth recording. Truncating the
    sorted-by-strike list instead (the obvious implementation) would keep only
    the deepest out-of-the-money calls, which is the opposite of useful.
    """
    if max_symbols <= 0:
        return []

    anchor = center if center and center > 0 else chain_median_strike(instruments, expiry)
    if anchor is None:
        log.warning("no strikes listed for expiry %s", expiry.isoformat())
        return []

    low, high = strike_window(anchor, radius, step)

    candidates: list[OptionMeta] = []
    for inst in instruments:
        if parse_expiry(inst.get("Expiry", "")) != expiry:
            continue
        option_type = (inst.get("OptionType", "") or "").strip().upper()
        if option_type not in OPTION_TYPES:
            continue
        strike = _strike_of(inst)
        if not (low <= strike <= high):
            continue
        identifier = (inst.get("Identifier", "") or "").strip()
        if not identifier:
            continue
        candidates.append(
            OptionMeta(
                identifier=identifier,
                exchange=exchange,
                expiry=expiry,
                strike=strike,
                option_type=option_type,
            )
        )

    # Nearest the money first, CE before PE at equal distance, so truncation
    # trims the wings symmetrically and keeps both legs of each strike together.
    candidates.sort(key=lambda meta: (abs(meta.strike - anchor), meta.strike, meta.option_type))

    if len(candidates) > max_symbols:
        log.warning(
            "option chain trimmed to %d of %d contracts nearest %0.f (max_symbols)",
            max_symbols,
            len(candidates),
            anchor,
        )
        candidates = candidates[:max_symbols]

    # Restore strike order for stable, readable logs and subscription order.
    candidates.sort(key=lambda meta: (meta.strike, meta.option_type))
    return candidates
