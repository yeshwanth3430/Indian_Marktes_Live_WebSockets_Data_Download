"""Append-only CSV sink.

This is the safety net: whatever happens to ClickHouse, the session is on disk.
Two deliberate differences from the original scripts:

* Files are opened for **append**, not truncate, so a restart mid-session no
  longer erases the morning's data.
* Rows are flushed on a timer rather than after every write; ``fsync``-per-tick
  across a hundred instruments is pure overhead.
"""

from __future__ import annotations

import asyncio
import contextlib
import csv
import logging
from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any, TextIO

from ..config import CsvConfig
from ..models import COLUMNS, Dataset
from .base import Sink

log = logging.getLogger(__name__)


class _Stream:
    """One open CSV file for one dataset."""

    __slots__ = ("day", "handle", "path", "writer")

    def __init__(self, handle: TextIO, writer: Any, day: date, path: Path) -> None:
        self.handle = handle
        self.writer = writer
        self.day = day
        self.path = path


class CsvSink(Sink):
    """Writes each dataset to its own daily CSV file."""

    name = "csv"

    #: Grace period for the flush loop to stop on shutdown.
    SHUTDOWN_TIMEOUT = 10.0

    def __init__(self, config: CsvConfig) -> None:
        self._config = config
        self._streams: dict[Dataset, _Stream] = {}
        self._task: asyncio.Task[None] | None = None
        self._closing = asyncio.Event()
        self._written = 0
        self._errors = 0

    async def start(self) -> None:
        self._config.directory.mkdir(parents=True, exist_ok=True)
        if self._config.flush_seconds > 0:
            self._task = asyncio.create_task(self._flush_loop(), name="csv-flush")
        log.info("csv sink ready", extra={"directory": str(self._config.directory)})

    async def close(self) -> None:
        self._closing.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(self._task), timeout=self.SHUTDOWN_TIMEOUT)
            except TimeoutError:
                self._task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self._task
            except Exception:
                log.exception("csv flush loop ended with an error")
            self._task = None

        for stream in self._streams.values():
            with contextlib.suppress(Exception):
                stream.handle.flush()
                stream.handle.close()
        self._streams.clear()
        log.info("csv sink closed", extra=self.stats())

    async def _flush_loop(self) -> None:
        """Flush on the timer until shutdown is signalled."""
        while not self._closing.is_set():
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._closing.wait(), timeout=self._config.flush_seconds)
            await self.flush()

    async def flush(self) -> None:
        for stream in self._streams.values():
            try:
                stream.handle.flush()
            except OSError as exc:
                self._errors += 1
                log.warning("could not flush %s: %s", stream.path, exc)

    def _path_for(self, dataset: Dataset, day: date) -> Path:
        stem = f"{self._config.prefix}_{dataset.value}"
        if self._config.rotate_daily:
            stem = f"{stem}_{day.isoformat()}"
        return self._config.directory / f"{stem}.csv"

    def _stream_for(self, dataset: Dataset, day: date) -> _Stream:
        stream = self._streams.get(dataset)
        if stream is not None:
            if not self._config.rotate_daily or stream.day == day:
                return stream
            # Date rolled over: close yesterday's file and open today's.
            with contextlib.suppress(Exception):
                stream.handle.flush()
                stream.handle.close()

        path = self._path_for(dataset, day)
        is_new = not path.exists() or path.stat().st_size == 0
        handle = path.open("a", newline="", encoding="utf-8")
        writer = csv.writer(handle)
        if is_new:
            writer.writerow(COLUMNS[dataset])
            handle.flush()
            log.info("csv file opened", extra={"dataset": dataset.value, "path": str(path)})

        stream = _Stream(handle, writer, day, path)
        self._streams[dataset] = stream
        return stream

    async def write(self, dataset: Dataset, row: Sequence[Any]) -> None:
        try:
            stream = self._stream_for(dataset, date.today())
            stream.writer.writerow([_render(value) for value in row])
            self._written += 1
        except OSError as exc:
            self._errors += 1
            log.warning("csv write failed for %s: %s", dataset, exc)

    def stats(self) -> dict[str, int]:
        return {"written": self._written, "errors": self._errors}


def _render(value: Any) -> Any:
    """Render a value for CSV, keeping timestamps in a ClickHouse-friendly form."""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.isoformat()
    return value


async def create_csv_sink(config: CsvConfig) -> CsvSink | None:
    """Build and start the CSV sink, or return ``None`` if disabled."""
    if not config.enabled:
        log.info("csv sink disabled by configuration")
        return None
    sink = CsvSink(config)
    await sink.start()
    return sink
