"""Resolving the tradable universe from the live option chain.

The strike grid, ATM, spot and expiries all come from a single
``option_chain`` call, so nothing depends on a stale instrument dump. The strike
step is derived from the chain itself rather than hard-coded, which keeps the
capture correct if the exchange ever changes it.

:func:`build_universe` is a pure function over an already-decoded chain snapshot,
so the selection logic is testable without the SDK; :func:`discover` is the thin
SDK-facing wrapper.
"""

from __future__ import annotations

import datetime as dt
import itertools
import logging
from dataclasses import dataclass
from typing import Any

from .errors import UniverseError
from .frames import paise_to_rupees
from .symbols import OPTION_TYPES, build_symbol, is_monthly, parse_expiry

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ChainSnapshot:
    """The decoded facts we need from an option chain, in rupees."""

    spot: float | None
    atm: float | None
    strikes: list[float]
    expiries: list[dt.date]


@dataclass(frozen=True, slots=True)
class Universe:
    """The contracts to capture, plus the context used to build them."""

    contracts: list[dict[str, Any]]
    atm: float
    spot: float | None
    step: int

    @property
    def symbols(self) -> set[str]:
        return {c["symbol"] for c in self.contracts}


def snapshot_from_chain(chain: Any, *, today: dt.date) -> ChainSnapshot:
    """Decode an SDK chain object into a plain, rupee-denominated snapshot."""
    expiries = sorted(e for e in (parse_expiry(x) for x in chain.all_expiries) if e and e >= today)
    strike_values = {paise_to_rupees(o.strike_price) for o in chain.ce if o.strike_price}
    strikes = sorted(s for s in strike_values if s is not None)
    return ChainSnapshot(
        spot=paise_to_rupees(chain.current_price),
        atm=paise_to_rupees(chain.at_the_money_strike),
        strikes=strikes,
        expiries=expiries,
    )


def infer_step(strikes: list[float]) -> int:
    """Smallest gap between adjacent listed strikes; 50 if it cannot be found."""
    gaps = [round(b - a) for a, b in itertools.pairwise(strikes) if b > a]
    return min(gaps) if gaps else 50


def build_universe(
    snapshot: ChainSnapshot,
    *,
    underlying: str,
    n_strikes: int,
    n_expiries: int,
    n_fut_months: int,
) -> Universe:
    """Select option and future contracts around the money.

    Options span ATM ± ``n_strikes`` across the nearest ``n_expiries`` expiries,
    intersected with the strikes the exchange actually lists so we never build a
    symbol for a strike that does not trade. Futures take the next
    ``n_fut_months`` monthly expiries.
    """
    if not snapshot.expiries:
        raise UniverseError("option chain returned no current or future expiries")

    step = infer_step(snapshot.strikes)

    atm = snapshot.atm
    if atm is None:
        basis = snapshot.spot
        if basis is None and snapshot.strikes:
            basis = snapshot.strikes[len(snapshot.strikes) // 2]
        if basis is None:
            raise UniverseError("cannot determine ATM: no ATM, spot, or strikes in chain")
        atm = basis
    atm = round(atm / step) * step

    wanted = [atm + k * step for k in range(-n_strikes, n_strikes + 1)]
    listed = set(snapshot.strikes)
    if listed:
        wanted = [s for s in wanted if s in listed]

    contracts: list[dict[str, Any]] = []

    for expiry in snapshot.expiries[:n_expiries]:
        weekly = not is_monthly(expiry, snapshot.expiries)
        for strike in wanted:
            for option_type in OPTION_TYPES:
                contracts.append(
                    {
                        "symbol": build_symbol(
                            underlying, expiry, strike, option_type, weekly=weekly
                        ),
                        "expiry": expiry,
                        "strike": f"{float(strike)}",
                        "instrument_type": option_type,
                    }
                )

    monthlies = [e for e in snapshot.expiries if is_monthly(e, snapshot.expiries)]
    for expiry in monthlies[:n_fut_months]:
        contracts.append(
            {
                "symbol": build_symbol(underlying, expiry, "", "FUT", weekly=False),
                "expiry": expiry,
                "strike": "",
                "instrument_type": "FUT",
            }
        )

    if not contracts:
        raise UniverseError(
            f"no contracts selected around ATM {atm} — check strike/expiry settings"
        )

    return Universe(contracts=contracts, atm=atm, spot=snapshot.spot, step=step)


def discover(
    client: Any,
    *,
    underlying: str,
    n_strikes: int,
    n_expiries: int,
    n_fut_months: int,
    today: dt.date,
) -> Universe:
    """Fetch the live chain and build the universe from it."""
    chain = client.option_chain(underlying).chain
    snapshot = snapshot_from_chain(chain, today=today)
    universe = build_universe(
        snapshot,
        underlying=underlying,
        n_strikes=n_strikes,
        n_expiries=n_expiries,
        n_fut_months=n_fut_months,
    )
    log.info(
        "universe resolved",
        extra={
            "spot": universe.spot,
            "atm": universe.atm,
            "step": universe.step,
            "contracts": len(universe.contracts),
        },
    )
    return universe
