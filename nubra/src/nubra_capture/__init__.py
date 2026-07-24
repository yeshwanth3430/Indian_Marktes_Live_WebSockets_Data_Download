"""Poll-based intraday capture of NIFTY futures and options from Nubra.

The Nubra SDK serves *historical* bars, not a live stream, so this captures the
day by re-fetching the whole session so far on a fixed interval and rewriting one
Parquet file per day atomically. That design is deliberately restart-safe: a crash
or redeploy loses nothing, because the next cycle refetches the full day.

The output schema (22 columns) matches the ``data_1m`` layout of the wider
pipeline, so a day captured here can be merged with pipeline output later.
"""

from __future__ import annotations

__version__ = "1.0.0"

__all__ = ["__version__"]
