"""Universe selection from a chain snapshot — pure, no SDK."""

from __future__ import annotations

import datetime as dt

import pytest

from nubra_capture.errors import UniverseError
from nubra_capture.universe import ChainSnapshot, build_universe, infer_step

EXPIRIES = [dt.date(2026, 5, 7), dt.date(2026, 5, 14), dt.date(2026, 5, 28)]


def snapshot(**over: object) -> ChainSnapshot:
    strikes = [24000.0 + 50 * i for i in range(-10, 11)]  # 23500 .. 24500 step 50
    base = {"spot": 24012.0, "atm": 24000.0, "strikes": strikes, "expiries": EXPIRIES}
    base.update(over)
    return ChainSnapshot(**base)  # type: ignore[arg-type]


def build(snap: ChainSnapshot, **over: object):
    kwargs = {"underlying": "NIFTY", "n_strikes": 2, "n_expiries": 1, "n_fut_months": 1}
    kwargs.update(over)
    return build_universe(snap, **kwargs)  # type: ignore[arg-type]


class TestInferStep:
    def test_smallest_gap_between_strikes(self) -> None:
        assert infer_step([24000.0, 24050.0, 24100.0]) == 50

    def test_falls_back_to_fifty_when_unknown(self) -> None:
        assert infer_step([]) == 50
        assert infer_step([24000.0]) == 50


class TestBuildUniverse:
    def test_selects_both_legs_around_atm(self) -> None:
        universe = build(snapshot(), n_strikes=2)

        strikes = {c["strike"] for c in universe.contracts if c["instrument_type"] in ("CE", "PE")}
        assert strikes == {"23900.0", "23950.0", "24000.0", "24050.0", "24100.0"}
        # 5 strikes x 2 legs = 10 options, for one expiry.
        options = [c for c in universe.contracts if c["instrument_type"] in ("CE", "PE")]
        assert len(options) == 10

    def test_adds_the_requested_number_of_futures(self) -> None:
        universe = build(snapshot(), n_fut_months=1)

        futures = [c for c in universe.contracts if c["instrument_type"] == "FUT"]
        assert len(futures) == 1
        assert futures[0]["symbol"] == "NIFTY26MAYFUT"  # 28th is May's monthly

    def test_only_lists_strikes_the_exchange_offers(self) -> None:
        # ATM at the top edge: strikes above 24500 are not listed, so are dropped.
        universe = build(snapshot(atm=24500.0), n_strikes=3)

        strikes = {float(c["strike"]) for c in universe.contracts if c["instrument_type"] == "CE"}
        assert max(strikes) == 24500.0

    def test_derives_atm_from_spot_when_absent(self) -> None:
        universe = build(snapshot(atm=None, spot=24040.0), n_strikes=1)

        # 24040 snaps to the nearest 50 → 24050.
        assert universe.atm == 24050.0

    def test_spans_multiple_expiries(self) -> None:
        universe = build(snapshot(), n_expiries=2, n_strikes=1)

        option_expiries = {c["expiry"] for c in universe.contracts if c["instrument_type"] == "CE"}
        assert option_expiries == {dt.date(2026, 5, 7), dt.date(2026, 5, 14)}

    def test_empty_expiries_is_an_error(self) -> None:
        with pytest.raises(UniverseError, match="no current or future expiries"):
            build(snapshot(expiries=[]))

    def test_unresolvable_atm_is_an_error(self) -> None:
        with pytest.raises(UniverseError, match="ATM"):
            build(snapshot(atm=None, spot=None, strikes=[]))

    def test_symbols_property_is_unique(self) -> None:
        universe = build(snapshot())

        assert len(universe.symbols) == len(universe.contracts)
