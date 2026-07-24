"""Symbol grammar and expiry classification — the core of what gets fetched."""

from __future__ import annotations

import datetime as dt

import pytest

from nubra_capture.symbols import build_symbol, is_monthly, parse_expiry


class TestParseExpiry:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("20260507", dt.date(2026, 5, 7)),
            ("2026-05-07", dt.date(2026, 5, 7)),
            ("2026-05-07T00:00:00", dt.date(2026, 5, 7)),
            (1778371200, dt.date(2026, 5, 10)),  # epoch seconds (UTC)
            (1778371200000, dt.date(2026, 5, 10)),  # epoch milliseconds
        ],
    )
    def test_parses_every_nubra_format(self, value: object, expected: dt.date) -> None:
        assert parse_expiry(value) == expected

    @pytest.mark.parametrize("value", [None, "", "   ", "garbage", "2026-13-40", "99999999"])
    def test_rejects_unusable_values(self, value: object) -> None:
        assert parse_expiry(value) is None

    def test_seconds_and_milliseconds_agree(self) -> None:
        secs, millis = 1_778_371_200, 1_778_371_200_000

        assert parse_expiry(secs) == parse_expiry(millis)


class TestIsMonthly:
    def test_last_expiry_of_the_month_is_monthly(self) -> None:
        weeklies = [dt.date(2026, 5, 7), dt.date(2026, 5, 14), dt.date(2026, 5, 28)]

        assert is_monthly(dt.date(2026, 5, 28), weeklies) is True
        assert is_monthly(dt.date(2026, 5, 7), weeklies) is False

    def test_only_expiry_in_a_month_is_monthly(self) -> None:
        assert is_monthly(dt.date(2026, 6, 25), [dt.date(2026, 6, 25)]) is True

    def test_ignores_other_months(self) -> None:
        expiries = [dt.date(2026, 5, 28), dt.date(2026, 6, 25)]

        # May's monthly is the 28th even though June's 25th is later overall.
        assert is_monthly(dt.date(2026, 5, 28), expiries) is True


class TestBuildSymbol:
    def test_weekly_call(self) -> None:
        # NIFTY | yy=26 | May weekly code=5 | day=07 | strike=24000 | CE
        assert (
            build_symbol("NIFTY", dt.date(2026, 5, 7), 24000, "CE", weekly=True)
            == "NIFTY2650724000CE"
        )

    def test_weekly_put(self) -> None:
        assert (
            build_symbol("NIFTY", dt.date(2026, 5, 7), 24000, "PE", weekly=True)
            == "NIFTY2650724000PE"
        )

    def test_october_weekly_uses_letter_code(self) -> None:
        # Oct→'O', Nov→'N', Dec→'D' in the weekly grammar.
        assert (
            build_symbol("NIFTY", dt.date(2026, 10, 8), 24000, "CE", weekly=True)
            == "NIFTY26O0824000CE"
        )

    def test_monthly_option_uses_the_alpha_month(self) -> None:
        assert (
            build_symbol("NIFTY", dt.date(2026, 5, 28), 24000, "PE", weekly=False)
            == "NIFTY26MAY24000PE"
        )

    def test_future_ignores_strike_and_weekly(self) -> None:
        assert (
            build_symbol("NIFTY", dt.date(2026, 5, 28), "", "FUT", weekly=True) == "NIFTY26MAYFUT"
        )

    def test_whole_number_strike_has_no_decimal(self) -> None:
        assert "24000CE" in build_symbol("NIFTY", dt.date(2026, 5, 7), 24000.0, "CE", weekly=True)

    def test_fractional_strike_is_preserved(self) -> None:
        assert "24000.5CE" in build_symbol("NIFTY", dt.date(2026, 5, 7), 24000.5, "CE", weekly=True)

    def test_two_digit_year_and_zero_padded_day(self) -> None:
        assert (
            build_symbol("NIFTY", dt.date(2026, 5, 1), 24000, "CE", weekly=True)
            == "NIFTY2650124000CE"
        )
