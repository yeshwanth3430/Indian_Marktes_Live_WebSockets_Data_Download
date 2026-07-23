"""Batched ClickHouse sink.

ClickHouse is built for few large inserts, not many small ones: every insert
creates a part, and a part per tick will exhaust the merge scheduler within
minutes (``TOO_MANY_PARTS``). Rows are therefore accumulated per table and
flushed when either the row threshold or the time threshold is reached.

The driver is synchronous, so inserts run in a worker thread — the event loop
that reads the socket is never blocked by network or merge latency.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Sequence
from typing import Any

import clickhouse_connect
from clickhouse_connect.driver.client import Client

from ..config import ClickHouseConfig, quote_identifier
from ..errors import GdflError
from ..models import COLUMNS, Dataset
from .base import Sink

log = logging.getLogger(__name__)


class ClickHouseSink(Sink):
    """Buffers rows per dataset and inserts them in batches."""

    name = "clickhouse"

    #: Grace period for the flush loop to finish its current batch on shutdown.
    SHUTDOWN_TIMEOUT = 30.0

    def __init__(self, config: ClickHouseConfig) -> None:
        self._config = config
        self._client: Client | None = None
        self._buffers: dict[Dataset, list[Sequence[Any]]] = {ds: [] for ds in Dataset}
        self._flush_now = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._closing = False
        self._written = 0
        self._dropped = 0
        self._failed_batches = 0

    # ── lifecycle ─────────────────────────────────────────────────────────────

    async def start(self) -> None:
        self._client = await asyncio.to_thread(self._connect)
        self._task = asyncio.create_task(self._flush_loop(), name="clickhouse-flush")
        log.info(
            "clickhouse sink ready",
            extra={
                "host": self._config.host,
                "database": self._config.database,
                "batch_rows": self._config.batch_rows,
                "batch_seconds": self._config.batch_seconds,
            },
        )

    def _connect(self) -> Client:
        client = clickhouse_connect.get_client(
            host=self._config.host,
            port=self._config.port,
            username=self._config.username,
            password=self._config.password,
            database=self._config.database,
            secure=self._config.secure,
            connect_timeout=int(self._config.connect_timeout),
            # Let the server merge our batches asynchronously; combined with
            # client-side batching this keeps part counts sane under load.
            settings={"async_insert": 1, "wait_for_async_insert": 0},
        )
        client.query("SELECT 1")
        return client

    async def close(self) -> None:
        # Ask the flush loop to finish and let it exit on its own. Cancelling a
        # task mid-insert risks losing the batch it is holding, so cancellation
        # is only the fallback if it overruns the grace period.
        self._closing = True
        if self._task is not None:
            self._flush_now.set()
            try:
                await asyncio.wait_for(asyncio.shield(self._task), timeout=self.SHUTDOWN_TIMEOUT)
            except TimeoutError:
                log.warning(
                    "flush loop did not stop within %.0fs — cancelling", self.SHUTDOWN_TIMEOUT
                )
                self._task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self._task
            except Exception:
                log.exception("flush loop ended with an error")
            self._task = None

        await self.flush()

        if self._client is not None:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(self._client.close)
            self._client = None
        log.info("clickhouse sink closed", extra=self.stats())

    # ── writing ───────────────────────────────────────────────────────────────

    async def write(self, dataset: Dataset, row: Sequence[Any]) -> None:
        if self._closing:
            return

        buffer = self._buffers[dataset]
        buffer.append(row)

        if self._buffered_rows() > self._config.max_buffered_rows:
            # Storage is unreachable and memory is finite. Shed the oldest rows,
            # which are the least useful, and rely on CSV for the full record.
            overflow = self._buffered_rows() - self._config.max_buffered_rows
            self._shed(overflow)

        if len(buffer) >= self._config.batch_rows:
            self._flush_now.set()

    def _buffered_rows(self) -> int:
        return sum(len(rows) for rows in self._buffers.values())

    def _shed(self, count: int) -> None:
        remaining = count
        for dataset, rows in self._buffers.items():
            if remaining <= 0:
                break
            drop = min(len(rows), remaining)
            if drop:
                del rows[:drop]
                remaining -= drop
                self._dropped += drop
                log.error(
                    "clickhouse buffer full — dropped %d %s rows (data is still in CSV)",
                    drop,
                    dataset,
                )

    async def _flush_loop(self) -> None:
        """Flush on whichever comes first: a full batch, the timer, or shutdown."""
        while True:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._flush_now.wait(), timeout=self._config.batch_seconds)
            self._flush_now.clear()

            try:
                await self.flush()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("unexpected error in clickhouse flush loop")

            if self._closing:
                return

    async def flush(self) -> None:
        if self._client is None:
            return
        for dataset in Dataset:
            rows = self._buffers[dataset]
            if not rows:
                continue
            # Detach the batch first: writes arriving during the insert land in
            # the fresh list instead of being lost or inserted twice.
            batch, self._buffers[dataset] = rows, []
            await self._insert(dataset, batch)

    async def _insert(self, dataset: Dataset, batch: list[Sequence[Any]]) -> None:
        table = quote_identifier(self._config.table_for(dataset))
        columns = list(COLUMNS[dataset])
        attempts = self._config.insert_retries + 1

        for attempt in range(1, attempts + 1):
            try:
                await asyncio.to_thread(
                    self._client.insert,  # type: ignore[union-attr]
                    table,
                    batch,
                    column_names=columns,
                )
                self._written += len(batch)
                log.debug("inserted %d rows into %s", len(batch), table)
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if attempt >= attempts:
                    self._failed_batches += 1
                    self._dropped += len(batch)
                    log.error(
                        "dropping %d %s rows after %d failed insert attempts: %s "
                        "(rows remain in the CSV backup)",
                        len(batch),
                        dataset,
                        attempts,
                        exc,
                    )
                    return

                delay = self._config.retry_backoff.delay_for(attempt)
                log.warning(
                    "insert into %s failed (attempt %d/%d): %s — retrying in %.1fs",
                    table,
                    attempt,
                    attempts,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)
                await self._reconnect()

    async def _reconnect(self) -> None:
        """Rebuild the client; a dropped HTTP session is the usual failure."""
        if self._client is not None:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(self._client.close)
        try:
            self._client = await asyncio.to_thread(self._connect)
        except Exception as exc:
            log.warning("clickhouse reconnect failed: %s", exc)

    def stats(self) -> dict[str, int]:
        return {
            "written": self._written,
            "dropped": self._dropped,
            "failed_batches": self._failed_batches,
            "buffered": self._buffered_rows(),
        }


async def create_clickhouse_sink(config: ClickHouseConfig) -> ClickHouseSink | None:
    """Build and start the sink, or return ``None`` if it is unreachable.

    An unreachable database degrades the process to CSV-only rather than
    stopping it: a market session cannot be replayed, but a database can be
    backfilled afterwards.
    """
    if not config.enabled:
        log.info("clickhouse sink disabled by configuration")
        return None

    sink = ClickHouseSink(config)
    try:
        await sink.start()
    except Exception as exc:
        log.error(
            "clickhouse unavailable at %s:%s — continuing with CSV only: %s",
            config.host,
            config.port,
            exc,
        )
        return None
    return sink


def open_client(config: ClickHouseConfig) -> Client:
    """Open a plain synchronous client, for schema management and health checks."""
    try:
        client = clickhouse_connect.get_client(
            host=config.host,
            port=config.port,
            username=config.username,
            password=config.password,
            database=config.database,
            secure=config.secure,
            connect_timeout=int(config.connect_timeout),
        )
        client.query("SELECT 1")
    except Exception as exc:
        raise GdflError(f"cannot reach ClickHouse at {config.host}:{config.port}: {exc}") from exc
    return client
