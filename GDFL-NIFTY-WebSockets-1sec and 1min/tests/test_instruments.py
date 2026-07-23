"""Expiry and option-chain selection."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from gdfl_feed.instruments import (
    available_expiries,
    chain_median_strike,
    parse_expiry,
    select_chain,
    select_expiry,
    strike_window,
)


def instrument(strike: float, option_type: str, expiry: str = "07May2026") -> dict[str, Any]:
    return {
        "Identifier": f"NIFTY{expiry.upper()}{option_type}{strike:.0f}",
        "Expiry": expiry,
        "OptionType": option_type,
        "StrikePrice": strike,
    }


def chain(strikes: list[float], expiry: str = "07May2026") -> list[dict[str, Any]]:
    return [instrument(s, side, expiry) for s in strikes for side in ("CE", "PE")]


class TestParseExpiry:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("07May2026", date(2026, 5, 7)),
            ("  07May2026  ", date(2026, 5, 7)),
            ("31DEC2026", date(2026, 12, 31)),
        ],
    )
    def test_parses_gdfl_format(self, text: str, expected: date) -> None:
        assert parse_expiry(text) == expected

    @pytest.mark.parametrize("text", ["", "  ", "2026-05-07", "07.05.2026", "garbage"])
    def test_rejects_other_formats(self, text: str) -> None:
        assert parse_expiry(text) is None


class TestSelectExpiry:
    def test_picks_the_nearest_upcoming(self) -> None:
        instruments = chain([100], "07May2026") + chain([100], "14May2026")

        assert select_expiry(instruments, today=date(2026, 5, 1)) == date(2026, 5, 7)

    def test_includes_todays_expiry(self) -> None:
        instruments = chain([100], "07May2026") + chain([100], "14May2026")

        assert select_expiry(instruments, today=date(2026, 5, 7)) == date(2026, 5, 7)

    def test_honours_an_available_request(self) -> None:
        instruments = chain([100], "07May2026") + chain([100], "14May2026")

        selected = select_expiry(instruments, requested=date(2026, 5, 14), today=date(2026, 5, 1))

        assert selected == date(2026, 5, 14)

    def test_falls_back_when_the_request_is_not_listed(self) -> None:
        instruments = chain([100], "07May2026")

        selected = select_expiry(instruments, requested=date(2026, 9, 9), today=date(2026, 5, 1))

        assert selected == date(2026, 5, 7)

    def test_uses_the_latest_when_everything_has_expired(self) -> None:
        instruments = chain([100], "07May2026") + chain([100], "14May2026")

        assert select_expiry(instruments, today=date(2027, 1, 1)) == date(2026, 5, 14)

    def test_returns_none_for_an_empty_master(self) -> None:
        assert select_expiry([], today=date(2026, 5, 1)) is None

    def test_unparseable_expiries_are_skipped(self) -> None:
        instruments = [{"Expiry": "not-a-date"}, *chain([100], "07May2026")]

        assert available_expiries(instruments) == [date(2026, 5, 7)]


class TestStrikeWindow:
    def test_snaps_to_the_strike_grid(self) -> None:
        assert strike_window(24_387.0, 700, 50) == (23_700.0, 25_100.0)

    def test_rejects_a_zero_step(self) -> None:
        with pytest.raises(ValueError, match="step"):
            strike_window(100, 10, 0)


class TestSelectChain:
    expiry = date(2026, 5, 7)

    def select(self, instruments: list[dict[str, Any]], **overrides: Any) -> list[Any]:
        kwargs: dict[str, Any] = {
            "expiry": self.expiry,
            "center": 24_400.0,
            "radius": 200.0,
            "step": 50.0,
            "max_symbols": 100,
            "exchange": "NFO",
        }
        kwargs.update(overrides)
        return select_chain(instruments, **kwargs)

    def test_selects_both_legs_within_the_window(self) -> None:
        instruments = chain([24_200, 24_300, 24_400, 24_500, 24_700])

        selected = self.select(instruments)

        assert {meta.strike for meta in selected} == {24_200, 24_300, 24_400, 24_500}
        assert {meta.option_type for meta in selected} == {"CE", "PE"}
        assert len(selected) == 8

    def test_excludes_other_expiries(self) -> None:
        instruments = chain([24_400], "07May2026") + chain([24_400], "14May2026")

        selected = self.select(instruments)

        assert all(meta.expiry == self.expiry for meta in selected)
        assert len(selected) == 2

    def test_ignores_futures_and_malformed_rows(self) -> None:
        instruments = [
            *chain([24_400]),
            {"Identifier": "NIFTYFUT", "Expiry": "07May2026", "OptionType": "XX", "StrikePrice": 0},
            {"Identifier": "", "Expiry": "07May2026", "OptionType": "CE", "StrikePrice": 24_400},
        ]

        selected = self.select(instruments)

        assert len(selected) == 2

    def test_trims_to_the_contracts_nearest_the_money(self) -> None:
        # The regression this guards: truncating a strike-sorted list keeps only
        # the deepest out-of-the-money calls and drops everything tradeable.
        instruments = chain([24_000 + 50 * i for i in range(21)])  # 24000..25000

        selected = self.select(instruments, radius=1000.0, max_symbols=6)

        assert len(selected) == 6
        assert {meta.strike for meta in selected} == {24_350, 24_400, 24_450}

    def test_keeps_both_legs_when_trimming(self) -> None:
        instruments = chain([24_000 + 50 * i for i in range(21)])

        selected = self.select(instruments, radius=1000.0, max_symbols=4)

        by_strike: dict[float, set[str]] = {}
        for meta in selected:
            by_strike.setdefault(meta.strike, set()).add(meta.option_type)
        assert all(sides == {"CE", "PE"} for sides in by_strike.values())

    def test_is_returned_in_strike_order(self) -> None:
        instruments = chain([24_500, 24_300, 24_400])

        selected = self.select(instruments)

        assert [meta.strike for meta in selected] == sorted(meta.strike for meta in selected)

    def test_falls_back_to_the_chain_median_without_a_spot(self) -> None:
        instruments = chain([24_000 + 50 * i for i in range(21)])

        selected = self.select(instruments, center=None, radius=100.0)

        # The median of 24000..25000 is 24500, so the window is 24400..24600.
        assert selected, "expected a window centred on the chain median"
        assert {meta.strike for meta in selected} == {24_400, 24_450, 24_500, 24_550, 24_600}

    def test_empty_when_nothing_is_in_range(self) -> None:
        assert self.select(chain([30_000]), center=24_400.0) == []

    def test_empty_when_the_symbol_budget_is_zero(self) -> None:
        assert self.select(chain([24_400]), max_symbols=0) == []

    def test_metadata_is_carried_through(self) -> None:
        selected = self.select(chain([24_400]))
        call = next(meta for meta in selected if meta.option_type == "CE")

        assert call.exchange == "NFO"
        assert call.expiry_str == "2026-05-07"
        assert call.label == "24400CE"


class TestChainMedianStrike:
    def test_returns_the_middle_strike(self) -> None:
        instruments = chain([100, 200, 300])

        assert chain_median_strike(instruments, date(2026, 5, 7)) == 200

    def test_none_when_the_expiry_has_no_strikes(self) -> None:
        assert chain_median_strike(chain([100]), date(2026, 6, 7)) is None
