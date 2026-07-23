"""Mapping GDFL messages onto storage records.

These tests pin the storage contract: a record's row must line up positionally
with the column list the sinks and the DDL share.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, ClassVar

import pytest

from gdfl_feed import normalize
from gdfl_feed.models import COLUMNS, Dataset, OptionMeta

TS = datetime(2026, 5, 7, 9, 30, 0)

META = OptionMeta(
    identifier="NIFTY07MAY2026CE24400",
    exchange="NFO",
    expiry=date(2026, 5, 7),
    strike=24_400.0,
    option_type="CE",
)


@pytest.mark.parametrize("dataset", list(Dataset))
def test_every_dataset_has_columns(dataset: Dataset) -> None:
    assert COLUMNS[dataset]


class TestSpotTick:
    message: ClassVar[dict[str, Any]] = {
        "LastTradePrice": 24_412.5,
        "Open": 24_300.0,
        "High": 24_450.0,
        "Low": 24_280.0,
        "Close": 24_350.0,
        "PriceChange": 62.5,
        "PriceChangePercentage": 0.26,
    }

    def test_maps_every_field(self) -> None:
        record = normalize.spot_tick(self.message, "NIFTY", TS)

        assert record.symbol == "NIFTY"
        assert record.ltp == 24_412.5
        assert record.prev_close == 24_350.0  # "Close" is the previous close on a tick
        assert record.change_pct == 0.26

    def test_row_matches_the_column_order(self) -> None:
        row = normalize.spot_tick(self.message, "NIFTY", TS).as_row()

        assert len(row) == len(COLUMNS[Dataset.SPOT_TICK])
        assert dict(zip(COLUMNS[Dataset.SPOT_TICK], row, strict=True))["ltp"] == 24_412.5

    def test_missing_fields_become_zero(self) -> None:
        record = normalize.spot_tick({}, "NIFTY", TS)

        assert (record.ltp, record.open, record.change) == (0.0, 0.0, 0.0)


class TestOptionTick:
    message: ClassVar[dict[str, Any]] = {
        "LastTradePrice": 120.5,
        "BuyPrice": 120.0,
        "BuyQty": 750,
        "SellPrice": 121.0,
        "SellQty": 1500,
        "Open": 100.0,
        "High": 130.0,
        "Low": 95.0,
        "Close": 98.0,
        "TotalQtyTraded": 250_000,
        "LastTradeQty": 75,
        "OpenInterest": 1_200_000,
        "OpenInterestChange": -25_000,
        "AverageTradedPrice": 118.25,
    }

    def test_maps_quote_and_open_interest_fields(self) -> None:
        record = normalize.option_tick(self.message, META, TS)

        assert (record.bid, record.ask) == (120.0, 121.0)
        assert (record.bid_qty, record.ask_qty) == (750, 1500)
        assert record.oi_change == -25_000
        assert record.vwap == 118.25

    def test_takes_contract_details_from_metadata(self) -> None:
        record = normalize.option_tick(self.message, META, TS)

        assert record.symbol == META.identifier
        assert record.strike == 24_400.0
        assert record.option_type == "CE"
        assert record.expiry == date(2026, 5, 7)

    def test_row_matches_the_column_order(self) -> None:
        row = normalize.option_tick(self.message, META, TS).as_row()
        mapped = dict(zip(COLUMNS[Dataset.OPTION_TICK], row, strict=True))

        assert mapped["oi"] == 1_200_000
        assert mapped["tick_volume"] == 75
        assert mapped["volume"] == 250_000


class TestBars:
    def test_spot_bar_close_comes_from_the_bar(self) -> None:
        message = {"Open": 1.0, "High": 4.0, "Low": 0.5, "Close": 3.0, "Volume": 900}

        record = normalize.spot_bar(message, "NIFTY", TS)

        assert (record.open, record.high, record.low, record.close) == (1.0, 4.0, 0.5, 3.0)
        assert record.volume == 900

    def test_spot_bar_falls_back_to_the_last_trade(self) -> None:
        message = {"Open": 1.0, "LastTradePrice": 2.5, "TotalQtyTraded": 42}

        record = normalize.spot_bar(message, "NIFTY", TS)

        assert record.close == 2.5
        assert record.volume == 42

    def test_option_bar_uses_the_string_expiry(self) -> None:
        record = normalize.option_bar({"Close": 7.0}, META, TS)

        assert record.expiry_date == "2026-05-07"
        assert isinstance(record.expiry_date, str)
        assert record.right == "CE"

    def test_option_bar_row_matches_the_column_order(self) -> None:
        row = normalize.option_bar({"Open": 1.0, "Close": 7.0}, META, TS).as_row()
        mapped = dict(zip(COLUMNS[Dataset.OPTION_BAR], row, strict=True))

        assert mapped["right"] == "CE"
        assert mapped["close"] == 7.0
        assert mapped["time_date"] == TS


@pytest.mark.parametrize(
    ("record", "dataset"),
    [
        (normalize.spot_tick({}, "NIFTY", TS), Dataset.SPOT_TICK),
        (normalize.option_tick({}, META, TS), Dataset.OPTION_TICK),
        (normalize.spot_bar({}, "NIFTY", TS), Dataset.SPOT_BAR),
        (normalize.option_bar({}, META, TS), Dataset.OPTION_BAR),
    ],
)
def test_records_declare_their_dataset(record: object, dataset: Dataset) -> None:
    assert record.dataset is dataset  # type: ignore[attr-defined]
    assert len(record.as_row()) == len(COLUMNS[dataset])  # type: ignore[attr-defined]
