"""Ingestion of Global Datafeeds (GDFL) real-time index and option data.

The package streams two resolutions off a single GDFL WebSocket session:

* ``SubscribeRealtime`` → ~1-second ticks for the index spot and its option chain
* ``SubscribeSnapshot`` → 1-minute OHLC bars for the same instruments

and fans every record out to ClickHouse (batched) and to CSV (append-only,
rotated daily) so a ClickHouse outage never costs a trading day of data.
"""

from __future__ import annotations

__version__ = "1.0.0"

__all__ = ["__version__"]
