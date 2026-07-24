"""Historical-data fetching, batched and rate-limited.

Nubra serves at most five instruments per request, so the universe is chunked;
each request is throttled and retried on transient errors. A failed batch is
counted and skipped, not fatal — one bad chunk must not lose the whole cycle.
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from collections.abc import Callable, Iterator, Sequence
from typing import Any

import pandas as pd

from .config import CaptureConfig
from .errors import MarketClosedError
from .frames import FIELDS, combine, contract_frame
from .market import fetch_window
from .ratelimit import RateLimiter

log = logging.getLogger(__name__)

_TRANSIENT_MARKERS = (
    "403",
    "forbidden",
    "timeout",
    "max retries",
    "connection",
    "reset by peer",
    "502",
    "503",
    "504",
)


def _chunks(seq: Sequence[Any], size: int) -> Iterator[Sequence[Any]]:
    for i in range(0, len(seq), size):
        yield seq[i : i + size]


def _is_transient(error: Exception) -> bool:
    message = str(error).lower()
    return any(marker in message for marker in _TRANSIENT_MARKERS)


class Fetcher:
    """Pulls historical bars for a universe within the current session window."""

    def __init__(
        self,
        client: Any,
        config: CaptureConfig,
        *,
        limiter: RateLimiter | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._client = client
        self._config = config
        self._limiter = limiter or RateLimiter(config.max_calls_per_min)
        self._sleep = sleep

    def _request(
        self, batch: Sequence[str], req_type: str, day: dt.date
    ) -> tuple[dict[str, Any], bool]:
        """One historical_data call for up to five symbols → ``{symbol: chart}``.

        Returns ``(results, failed)``; ``failed`` is True only after retries are
        exhausted on a transient error, so the caller can count it and move on.
        """
        window = fetch_window(day)
        if window is None:
            raise MarketClosedError(
                "market has not opened yet — historical fetches start after 09:15 IST"
            )
        start_date, end_date = window

        out: dict[str, Any] = {}
        for attempt in range(self._config.max_retries + 1):
            self._limiter.acquire()
            self._sleep(self._config.api_call_delay)
            try:
                resp = self._client.historical_data(
                    {
                        "exchange": self._config.exchange,
                        "type": req_type,
                        "values": list(batch),
                        "fields": list(FIELDS),
                        "startDate": start_date,
                        "endDate": end_date,
                        "interval": self._config.interval,
                        "intraDay": True,
                        "realTime": False,
                    }
                )
            except Exception as exc:
                if _is_transient(exc) and attempt < self._config.max_retries:
                    wait = self._config.retry_backoff[
                        min(attempt, len(self._config.retry_backoff) - 1)
                    ]
                    log.warning(
                        "transient error on %s (attempt %d) — retrying in %ds: %s",
                        batch[0],
                        attempt + 1,
                        wait,
                        str(exc)[:80],
                    )
                    self._sleep(wait)
                    continue
                log.error("batch failed for %s…: %s", batch[0], str(exc)[:80])
                return out, True

            if not resp or not resp.result or not resp.result[0].values:
                return out, False
            for instrument in resp.result[0].values:
                out.update(instrument)
            return out, False

        return out, False

    def fetch_all(
        self, contracts: list[dict[str, Any]], day: dt.date
    ) -> tuple[pd.DataFrame | None, int]:
        """Fetch every contract for ``day``; returns ``(frame, failed_batches)``."""
        meta = {c["symbol"]: c for c in contracts}
        options = [s for s, m in meta.items() if m["instrument_type"] in ("CE", "PE")]
        futures = [s for s, m in meta.items() if m["instrument_type"] == "FUT"]

        frames: list[pd.DataFrame] = []
        failures = 0
        size = self._config.max_instruments_per_request

        for req_type, symbols in (("FUT", futures), ("OPT", options)):
            for batch in _chunks(symbols, size):
                results, failed = self._request(batch, req_type, day)
                failures += int(failed)
                for symbol, chart in results.items():
                    if symbol not in meta:
                        continue
                    frame = contract_frame(symbol, chart, meta[symbol])
                    if frame is not None:
                        frames.append(frame)

        return combine(frames), failures

    def probe_intraday(self, contracts: list[dict[str, Any]], day: dt.date) -> None:
        """Confirm the feed returns bars before committing to the capture loop.

        Historically the ``intraDay`` flag's behaviour varied; a probe that comes
        back empty means the market is not really open or the payload was
        rejected, and failing here beats a silent loop that writes nothing.
        """
        if fetch_window(day) is None:
            raise MarketClosedError("market has not opened yet — cannot probe before 09:15 IST")

        probe = next((c["symbol"] for c in contracts if c["instrument_type"] == "FUT"), None)
        if probe is None:
            probe = contracts[0]["symbol"]
        req_type = "FUT" if probe.endswith("FUT") else "OPT"

        results, _ = self._request([probe], req_type, day)
        chart = results.get(probe)
        bars = len(getattr(chart, "close", []) or []) if chart else 0
        log.info("probe %s → %d bars", probe, bars)
        if bars == 0:
            raise MarketClosedError(
                "probe returned 0 bars — the market is likely not open yet, "
                "or Nubra rejected the request payload"
            )
