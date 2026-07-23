"""Feed orchestration: subscribe, dispatch, record.

Startup follows a fixed order because each step depends on the last:

1. Start the sinks — nothing is subscribed before there is somewhere to put it.
2. Authenticate.
3. Discover the live spot level, which anchors the option-strike window.
4. Load the instrument master and select the expiry and chain.
5. Subscribe, then stream until stopped.

Shutdown is the reverse and always runs: buffered rows are flushed before the
process exits, so a Ctrl-C or a SIGTERM from the orchestrator costs no data.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import Counter
from typing import Any

from . import normalize, protocol
from .client import GdflClient
from .config import AppConfig
from .instruments import select_chain, select_expiry
from .models import Dataset, InstrumentRef, OptionMeta, Record
from .sinks import SinkGroup, build_sinks

log = logging.getLogger(__name__)


class FeedRunner:
    """Runs one index feed for the lifetime of the process."""

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._stop = asyncio.Event()
        self._sinks: SinkGroup | None = None
        self._options: dict[str, OptionMeta] = {}
        self._spot_symbol: str | None = None
        self._counts: Counter[str] = Counter()
        self._started_at = 0.0

    def request_stop(self) -> None:
        """Ask the run loop to wind down (signal-handler safe)."""
        if not self._stop.is_set():
            log.info("shutdown requested")
            self._stop.set()

    # ── main entry point ──────────────────────────────────────────────────────

    async def run(self) -> int:
        """Run until stopped. Returns a process exit code."""
        self._started_at = time.monotonic()
        client = GdflClient(self._config.feed, self._config.api_key)
        stats_task: asyncio.Task[None] | None = None

        try:
            self._sinks = await build_sinks(self._config)
            await client.connect()

            spot = await self._resolve_spot(client)
            subscribed = await self._subscribe_options(client, spot_price=spot[1] if spot else None)

            if spot is None and not subscribed:
                log.error("nothing to subscribe to — check exchange, product and entitlements")
                return 1

            if self._config.stats_interval_seconds > 0:
                stats_task = asyncio.create_task(self._stats_loop(), name="stats")

            log.info("streaming — send SIGINT or SIGTERM to stop")
            await self._consume(client)
            return 0

        except asyncio.CancelledError:
            raise
        finally:
            if stats_task is not None:
                stats_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await stats_task
            await client.close()
            if self._sinks is not None:
                await self._sinks.flush()
                await self._sinks.close()
            self._log_stats(final=True)

    # ── startup steps ─────────────────────────────────────────────────────────

    async def _resolve_spot(self, client: GdflClient) -> tuple[InstrumentRef, float] | None:
        """Subscribe the index and learn its current level.

        Each configured candidate is tried in turn; ones that produce no tick are
        unsubscribed so we do not leave dead subscriptions on the session.
        """
        if not self._config.spot.enabled:
            log.info("spot subscription disabled by configuration")
            return None

        for candidate in self._config.spot.candidates:
            log.info("probing spot %s", candidate)
            await client.subscribe(candidate)

            tick = await client.wait_for_tick([candidate], self._config.feed.spot_probe_timeout)
            if tick is not None:
                price = protocol.as_float(tick, "LastTradePrice")
                if price > 0:
                    self._spot_symbol = candidate.symbol
                    log.info("spot resolved", extra={"instrument": str(candidate), "ltp": price})
                    # Record the probe tick rather than discarding it.
                    await self._dispatch(tick)
                    return (candidate, price)

            log.warning("no ticks from %s — trying the next candidate", candidate)
            await client.unsubscribe(candidate)

        log.warning(
            "spot level unavailable (market closed, or not entitled) — "
            "the strike window will be centred on the option chain instead"
        )
        return None

    async def _subscribe_options(self, client: GdflClient, *, spot_price: float | None) -> bool:
        """Select and subscribe the option chain. Returns whether anything was."""
        options = self._config.options
        instruments = await client.fetch_instruments(options.exchange, options.product)
        if not instruments:
            log.error("instrument master for %s/%s is empty", options.exchange, options.product)
            return False

        expiry = select_expiry(instruments, requested=options.expiry)
        if expiry is None:
            log.error("no usable expiry found for %s/%s", options.exchange, options.product)
            return False

        chain = select_chain(
            instruments,
            expiry=expiry,
            center=spot_price,
            radius=options.strike_radius,
            step=options.strike_step,
            max_symbols=options.max_symbols,
            exchange=options.exchange,
        )
        if not chain:
            log.error("no contracts matched the strike window for expiry %s", expiry)
            return False

        self._options = {meta.identifier: meta for meta in chain}
        log.info(
            "option chain selected",
            extra={
                "expiry": expiry.isoformat(),
                "contracts": len(chain),
                "strike_low": chain[0].strike,
                "strike_high": chain[-1].strike,
            },
        )

        await client.subscribe_many(
            [InstrumentRef(meta.exchange, meta.identifier) for meta in chain]
        )
        log.info("subscribed %d option contracts (realtime + snapshot)", len(chain))
        return True

    # ── streaming ─────────────────────────────────────────────────────────────

    async def _consume(self, client: GdflClient) -> None:
        async for message in client.stream(self._stop):
            try:
                await self._dispatch(message)
            except asyncio.CancelledError:
                raise
            except Exception:
                self._counts["errors"] += 1
                log.exception("failed to handle message", extra={"raw": str(message)[:500]})

    async def _dispatch(self, message: dict[str, Any]) -> None:
        """Route one market message to the right record type and sinks."""
        kind = protocol.message_type(message)
        symbol = protocol.identifier(message)
        if not symbol:
            return

        is_spot = self._spot_symbol is not None and symbol.upper() == self._spot_symbol.upper()
        meta = self._options.get(symbol)
        if not is_spot and meta is None:
            self._counts["unknown_symbol"] += 1
            return

        timestamp = protocol.timestamp_of(message)

        record: Record
        if kind == protocol.MessageType.REALTIME_RESULT:
            if is_spot:
                record = normalize.spot_tick(message, symbol, timestamp)
            else:
                assert meta is not None
                record = normalize.option_tick(message, meta, timestamp)
        elif kind in protocol.SNAPSHOT_RESULTS:
            if is_spot:
                record = normalize.spot_bar(message, symbol, timestamp)
            else:
                assert meta is not None
                record = normalize.option_bar(message, meta, timestamp)
        else:
            self._counts[f"ignored_{kind or 'unnamed'}"] += 1
            return

        await self._store(record)

    async def _store(self, record: Record) -> None:
        assert self._sinks is not None
        dataset: Dataset = record.dataset
        await self._sinks.write(dataset, record.as_row())
        self._counts[dataset.value] += 1

        if log.isEnabledFor(logging.DEBUG):
            log.debug("%s %s", dataset.value, record.as_row())

    # ── observability ─────────────────────────────────────────────────────────

    async def _stats_loop(self) -> None:
        while True:
            await asyncio.sleep(self._config.stats_interval_seconds)
            self._log_stats()

    def _log_stats(self, *, final: bool = False) -> None:
        elapsed = max(time.monotonic() - self._started_at, 1e-9)
        records = sum(self._counts[ds.value] for ds in Dataset)
        payload: dict[str, Any] = {
            "uptime_s": round(elapsed, 1),
            "records": records,
            "records_per_s": round(records / elapsed, 2),
            **{ds.value: self._counts[ds.value] for ds in Dataset},
            **{k: v for k, v in self._counts.items() if k not in {ds.value for ds in Dataset}},
        }
        if self._sinks is not None:
            payload.update(self._sinks.stats())
        log.info("final totals" if final else "throughput", extra=payload)
