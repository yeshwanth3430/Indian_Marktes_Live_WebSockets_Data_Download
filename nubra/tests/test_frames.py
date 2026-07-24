"""Schema mapping: SDK response → the fixed 22-column frame."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from nubra_capture.frames import (
    CANONICAL_COLUMNS,
    FIELDS,
    PRICE_FIELDS,
    combine,
    contract_frame,
    isoformat_expiries,
    paise_to_rupees,
    write_atomic,
)


@dataclass
class Point:
    timestamp: int  # nanoseconds
    value: float | None


class Chart:
    """Stands in for an SDK StockChart: attribute-per-field lists of points."""

    def __init__(self, **fields: list[Point]) -> None:
        for name, points in fields.items():
            setattr(self, name, points)


# 09:15:00 and 09:15:01 IST, in ns since the epoch.
T0 = 1_778_369_100_000_000_000
T1 = T0 + 1_000_000_000


def meta(**over: object) -> dict[str, object]:
    base = {"instrument_type": "CE", "strike": "24000.0", "expiry": "2026-05-07"}
    base.update(over)
    return base


class TestPaiseToRupees:
    def test_scales_by_a_hundred(self) -> None:
        assert paise_to_rupees(2_412_550) == 24_125.50

    def test_passes_none_through(self) -> None:
        assert paise_to_rupees(None) is None


class TestContractFrame:
    def test_has_the_canonical_columns_in_order(self) -> None:
        chart = Chart(close=[Point(T0, 10_000), Point(T1, 10_100)])

        frame = contract_frame("NIFTY2650724000CE", chart, meta())

        assert list(frame.columns) == list(CANONICAL_COLUMNS)
        assert len(frame.columns) == 22

    def test_price_fields_are_scaled_to_rupees(self) -> None:
        chart = Chart(close=[Point(T0, 10_000)])  # 10000 paise → 100.0

        frame = contract_frame("SYM", chart, meta())

        assert frame["close"].iloc[0] == 100.0

    def test_non_price_fields_are_not_scaled(self) -> None:
        chart = Chart(
            close=[Point(T0, 10_000)],
            cumulative_oi=[Point(T0, 12_345)],
        )

        frame = contract_frame("SYM", chart, meta())

        assert frame["cumulative_oi"].iloc[0] == 12_345

    def test_absent_fields_become_all_nan_columns(self) -> None:
        chart = Chart(close=[Point(T0, 10_000)])

        frame = contract_frame("SYM", chart, meta())

        assert frame["delta"].isna().all()
        # Every field column still exists despite only 'close' having data.
        assert all(field in frame.columns for field in FIELDS)

    def test_labels_come_from_meta(self) -> None:
        chart = Chart(close=[Point(T0, 10_000)])

        frame = contract_frame("SYM", chart, meta(instrument_type="PE", strike="24500.0"))

        assert frame["symbol"].iloc[0] == "SYM"
        assert frame["instrument_type"].iloc[0] == "PE"
        assert frame["strike"].iloc[0] == "24500.0"

    def test_none_when_no_field_has_data(self) -> None:
        assert contract_frame("SYM", Chart(), meta()) is None

    def test_index_is_ist(self) -> None:
        chart = Chart(close=[Point(T0, 10_000)])

        frame = contract_frame("SYM", chart, meta())

        assert str(frame["datetime_IST"].iloc[0].tz) == "Asia/Kolkata"


class TestCombine:
    def test_concatenates_and_sorts(self) -> None:
        a = contract_frame("BBB", Chart(close=[Point(T1, 1)]), meta())
        b = contract_frame("AAA", Chart(close=[Point(T0, 2)]), meta())

        combined = combine([a, b])

        assert list(combined["symbol"]) == ["AAA", "BBB"]
        assert list(combined.columns) == list(CANONICAL_COLUMNS)

    def test_none_for_no_frames(self) -> None:
        assert combine([]) is None


class TestWriteAtomic:
    def test_round_trips_through_parquet(self, tmp_path) -> None:
        frame = contract_frame("SYM", Chart(close=[Point(T0, 10_000)]), meta())
        path = tmp_path / "2026-05-07.parquet"

        write_atomic(frame, path)

        assert path.exists()
        assert not (tmp_path / "2026-05-07.parquet.tmp").exists()
        back = pd.read_parquet(path)
        assert back["close"].iloc[0] == 100.0

    def test_csv_is_written_when_requested(self, tmp_path) -> None:
        frame = contract_frame("SYM", Chart(close=[Point(T0, 10_000)]), meta())
        path = tmp_path / "2026-05-07.parquet"

        write_atomic(frame, path, write_csv=True)

        assert (tmp_path / "2026-05-07.csv").exists()


def test_price_fields_are_a_subset_of_fields() -> None:
    assert set(FIELDS) >= PRICE_FIELDS


def test_isoformat_expiries_is_sorted_and_unique() -> None:
    import datetime as dt

    contracts = [
        {"expiry": dt.date(2026, 5, 14)},
        {"expiry": dt.date(2026, 5, 7)},
        {"expiry": dt.date(2026, 5, 7)},
    ]

    assert isoformat_expiries(contracts) == ["2026-05-07", "2026-05-14"]
