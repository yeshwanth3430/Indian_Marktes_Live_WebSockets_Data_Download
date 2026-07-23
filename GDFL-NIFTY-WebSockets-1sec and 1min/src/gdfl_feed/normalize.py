"""Mapping GDFL messages onto storage records.

The GDFL field names (``LastTradePrice``, ``BuyQty``, …) are confined to this
module and :mod:`gdfl_feed.protocol`; everything downstream deals in the typed
records from :mod:`gdfl_feed.models`.

Note that ``Close`` means different things by resolution: in a realtime tick it
is the *previous* session's close, while in a one-minute snapshot it is the
bar's closing price. That is the wire protocol's choice, not ours, and the two
functions below reflect it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .models import OptionBar, OptionMeta, OptionTick, SpotBar, SpotTick
from .protocol import as_float, as_int


def spot_tick(message: dict[str, Any], symbol: str, timestamp: datetime) -> SpotTick:
    return SpotTick(
        time_date=timestamp,
        symbol=symbol,
        ltp=as_float(message, "LastTradePrice"),
        open=as_float(message, "Open"),
        high=as_float(message, "High"),
        low=as_float(message, "Low"),
        prev_close=as_float(message, "Close"),
        change=as_float(message, "PriceChange"),
        change_pct=as_float(message, "PriceChangePercentage"),
    )


def option_tick(message: dict[str, Any], meta: OptionMeta, timestamp: datetime) -> OptionTick:
    return OptionTick(
        time_date=timestamp,
        symbol=meta.identifier,
        expiry=meta.expiry,
        strike=meta.strike,
        option_type=meta.option_type,
        ltp=as_float(message, "LastTradePrice"),
        bid=as_float(message, "BuyPrice"),
        bid_qty=as_int(message, "BuyQty"),
        ask=as_float(message, "SellPrice"),
        ask_qty=as_int(message, "SellQty"),
        open=as_float(message, "Open"),
        high=as_float(message, "High"),
        low=as_float(message, "Low"),
        prev_close=as_float(message, "Close"),
        volume=as_int(message, "TotalQtyTraded"),
        tick_volume=as_int(message, "LastTradeQty"),
        oi=as_int(message, "OpenInterest"),
        oi_change=as_int(message, "OpenInterestChange"),
        vwap=as_float(message, "AverageTradedPrice"),
    )


def spot_bar(message: dict[str, Any], symbol: str, timestamp: datetime) -> SpotBar:
    return SpotBar(
        time_date=timestamp,
        stock_code=symbol,
        open=as_float(message, "Open"),
        high=as_float(message, "High"),
        low=as_float(message, "Low"),
        close=as_float(message, "Close", "LastTradePrice"),
        volume=as_int(message, "Volume", "TotalQtyTraded"),
    )


def option_bar(message: dict[str, Any], meta: OptionMeta, timestamp: datetime) -> OptionBar:
    return OptionBar(
        time_date=timestamp,
        strike=meta.strike,
        right=meta.option_type,
        expiry_date=meta.expiry_str,
        open=as_float(message, "Open"),
        high=as_float(message, "High"),
        low=as_float(message, "Low"),
        close=as_float(message, "Close", "LastTradePrice"),
    )
