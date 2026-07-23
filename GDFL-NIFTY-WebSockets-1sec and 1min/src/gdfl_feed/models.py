"""Datasets, column orders, and the typed records written to every sink.

Column names and their order are part of the storage contract: they must match
the ClickHouse DDL in ``schema/`` and the CSV headers exactly. Both sinks derive
their layout from :data:`COLUMNS`, so a schema change is made in one place.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import Any


class Dataset(StrEnum):
    """The four logical streams the feed produces.

    A :class:`~enum.StrEnum` so members interpolate as their plain value in log
    messages, file names, and table lookups.
    """

    SPOT_TICK = "spot_tick"
    OPTION_TICK = "option_tick"
    SPOT_BAR = "spot_bar"
    OPTION_BAR = "option_bar"


#: Column order per dataset. Rows are emitted as positional lists in this order.
COLUMNS: dict[Dataset, tuple[str, ...]] = {
    Dataset.SPOT_TICK: (
        "time_date",
        "symbol",
        "ltp",
        "open",
        "high",
        "low",
        "prev_close",
        "change",
        "change_pct",
    ),
    Dataset.OPTION_TICK: (
        "time_date",
        "symbol",
        "expiry",
        "strike",
        "option_type",
        "ltp",
        "bid",
        "bid_qty",
        "ask",
        "ask_qty",
        "open",
        "high",
        "low",
        "prev_close",
        "volume",
        "tick_volume",
        "oi",
        "oi_change",
        "vwap",
    ),
    Dataset.SPOT_BAR: (
        "time_date",
        "stock_code",
        "open",
        "high",
        "low",
        "close",
        "volume",
    ),
    Dataset.OPTION_BAR: (
        "time_date",
        "strike",
        "right",
        "expiry_date",
        "open",
        "high",
        "low",
        "close",
    ),
}


@dataclass(frozen=True, slots=True)
class InstrumentRef:
    """An exchange/symbol pair as GDFL addresses it."""

    exchange: str
    symbol: str

    def __str__(self) -> str:
        return f"{self.exchange}/{self.symbol}"


@dataclass(frozen=True, slots=True)
class OptionMeta:
    """Static contract details, resolved once from the instrument master.

    Held out of the hot path so per-tick handling never re-parses an expiry.
    """

    identifier: str
    exchange: str
    expiry: date
    strike: float
    option_type: str  # "CE" | "PE"

    @property
    def expiry_str(self) -> str:
        """ISO date, matching the ``String`` expiry column of the 1-minute table."""
        return self.expiry.isoformat()

    @property
    def label(self) -> str:
        return f"{self.strike:.0f}{self.option_type}"


@dataclass(frozen=True, slots=True)
class SpotTick:
    """One ~1-second index quote."""

    time_date: datetime
    symbol: str
    ltp: float
    open: float
    high: float
    low: float
    prev_close: float
    change: float
    change_pct: float

    dataset = Dataset.SPOT_TICK

    def as_row(self) -> list[Any]:
        return [
            self.time_date,
            self.symbol,
            self.ltp,
            self.open,
            self.high,
            self.low,
            self.prev_close,
            self.change,
            self.change_pct,
        ]


@dataclass(frozen=True, slots=True)
class OptionTick:
    """One ~1-second option quote, including depth-of-one and open interest."""

    time_date: datetime
    symbol: str
    expiry: date
    strike: float
    option_type: str
    ltp: float
    bid: float
    bid_qty: int
    ask: float
    ask_qty: int
    open: float
    high: float
    low: float
    prev_close: float
    volume: int
    tick_volume: int
    oi: int
    oi_change: int
    vwap: float

    dataset = Dataset.OPTION_TICK

    def as_row(self) -> list[Any]:
        return [
            self.time_date,
            self.symbol,
            self.expiry,
            self.strike,
            self.option_type,
            self.ltp,
            self.bid,
            self.bid_qty,
            self.ask,
            self.ask_qty,
            self.open,
            self.high,
            self.low,
            self.prev_close,
            self.volume,
            self.tick_volume,
            self.oi,
            self.oi_change,
            self.vwap,
        ]


@dataclass(frozen=True, slots=True)
class SpotBar:
    """One 1-minute index OHLCV bar."""

    time_date: datetime
    stock_code: str
    open: float
    high: float
    low: float
    close: float
    volume: int

    dataset = Dataset.SPOT_BAR

    def as_row(self) -> list[Any]:
        return [
            self.time_date,
            self.stock_code,
            self.open,
            self.high,
            self.low,
            self.close,
            self.volume,
        ]


@dataclass(frozen=True, slots=True)
class OptionBar:
    """One 1-minute option OHLC bar."""

    time_date: datetime
    strike: float
    right: str
    expiry_date: str
    open: float
    high: float
    low: float
    close: float

    dataset = Dataset.OPTION_BAR

    def as_row(self) -> list[Any]:
        return [
            self.time_date,
            self.strike,
            self.right,
            self.expiry_date,
            self.open,
            self.high,
            self.low,
            self.close,
        ]


Record = SpotTick | OptionTick | SpotBar | OptionBar
