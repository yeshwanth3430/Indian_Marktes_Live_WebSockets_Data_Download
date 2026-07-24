"""The output schema and the SDK-response → DataFrame mapping.

The 22-column layout is a contract shared with the wider pipeline's ``data_1m``
output, so a day captured here can be concatenated with pipeline data. The column
set and order are defined here once and never assembled ad hoc.

Nubra returns money *and* strikes in paise; price-like fields are divided by 100
on the way in so the Parquet holds rupees.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import pandas as pd

#: OHLC + depth + volume/OI + greeks, in the order Nubra returns them.
FIELDS: tuple[str, ...] = (
    "open",
    "high",
    "low",
    "close",
    "l1bid",
    "l1ask",
    "cumulative_volume",
    "cumulative_volume_premium",
    "cumulative_oi",
    "cumulative_volume_delta",
    "theta",
    "delta",
    "gamma",
    "vega",
    "iv_bid",
    "iv_ask",
    "iv_mid",
)

#: Fields quoted in paise that must be scaled to rupees.
PRICE_FIELDS: frozenset[str] = frozenset({"open", "high", "low", "close", "l1bid", "l1ask"})

LABEL_COLUMNS: tuple[str, ...] = (
    "datetime_IST",
    "symbol",
    "expiry",
    "strike",
    "instrument_type",
)

#: The full 22-column output schema.
CANONICAL_COLUMNS: tuple[str, ...] = LABEL_COLUMNS + FIELDS

IST_TZ = "Asia/Kolkata"


def paise_to_rupees(paise: float | None) -> float | None:
    """Nubra quotes money and strikes in paise."""
    return None if paise is None else paise / 100.0


def _series_from_points(points: Any, *, divide: int) -> pd.Series | None:
    """Turn a list of SDK time-series points into an IST-indexed Series."""
    if not points:
        return None
    index = pd.to_datetime([p.timestamp for p in points], unit="ns", utc=True).tz_convert(IST_TZ)
    values = [(p.value / divide) if p.value is not None else None for p in points]
    return pd.Series(values, index=index, dtype="float64")


def contract_frame(symbol: str, chart: Any, meta: dict[str, Any]) -> pd.DataFrame | None:
    """Build the fixed 22-column frame for one contract.

    A field the SDK did not return becomes an all-NaN column rather than being
    dropped, so every contract's frame has the same shape and concatenation never
    silently loses a column. Returns ``None`` only when the contract has no data
    at all (no usable index to build on).
    """
    series_by_field: dict[str, pd.Series] = {}
    reference_index: pd.Index | None = None

    for field in FIELDS:
        divide = 100 if field in PRICE_FIELDS else 1
        series = _series_from_points(getattr(chart, field, None), divide=divide)
        if series is not None and len(series) > 0:
            series_by_field[field] = series
            if reference_index is None or len(series) > len(reference_index):
                reference_index = series.index

    if reference_index is None:
        return None

    data: dict[str, pd.Series] = {}
    for field in FIELDS:
        if field in series_by_field:
            data[field] = series_by_field[field].reindex(reference_index)
        else:
            data[field] = pd.Series(float("nan"), index=reference_index, dtype="float64")

    frame = pd.DataFrame(data).sort_index()
    frame.insert(0, "instrument_type", meta["instrument_type"])
    frame.insert(0, "strike", meta["strike"])
    frame.insert(0, "expiry", meta["expiry"])
    frame.insert(0, "symbol", symbol)
    frame.insert(0, "datetime_IST", frame.index)
    return frame


def combine(frames: list[pd.DataFrame]) -> pd.DataFrame | None:
    """Concatenate per-contract frames into one canonical, sorted table."""
    if not frames:
        return None
    combined = pd.concat(frames, ignore_index=True)
    combined = combined.reindex(columns=list(CANONICAL_COLUMNS))
    return combined.sort_values(["symbol", "datetime_IST"]).reset_index(drop=True)


def write_atomic(frame: pd.DataFrame, path: Any, *, write_csv: bool = False) -> None:
    """Write Parquet (and optionally CSV) via a temp file + rename.

    The rename is atomic on POSIX, so a reader never sees a half-written file and
    a crash mid-write cannot corrupt the previous good day.
    """
    import os

    tmp = f"{path}.tmp"
    frame.to_parquet(tmp, index=False)
    os.replace(tmp, path)
    if write_csv:
        csv_path = str(path).replace(".parquet", ".csv")
        frame.to_csv(csv_path, index=False)


def isoformat_expiries(contracts: list[dict[str, Any]]) -> list[str]:
    """Distinct expiries in the universe, as ISO strings, for logging."""
    expiries = sorted({c["expiry"] for c in contracts})
    return [e.isoformat() if isinstance(e, dt.date) else str(e) for e in expiries]
