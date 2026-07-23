"""Sink interface and fan-out.

A sink accepts positional rows for a :class:`~gdfl_feed.models.Dataset` and is
responsible for its own buffering. :meth:`Sink.write` must never block the feed
loop: slow or failing storage is absorbed behind a buffer, not pushed back onto
the socket, because an unread socket means lost ticks.
"""

from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import Any

from ..models import Dataset

log = logging.getLogger(__name__)


class Sink(ABC):
    """Destination for market records."""

    #: Short name used in logs and statistics.
    name: str = "sink"

    async def start(self) -> None:
        """Acquire resources and start background flushing."""

    @abstractmethod
    async def write(self, dataset: Dataset, row: Sequence[Any]) -> None:
        """Accept one row. Must return promptly."""

    async def flush(self) -> None:
        """Push everything buffered to the destination."""

    async def close(self) -> None:
        """Flush and release resources."""

    def stats(self) -> dict[str, int]:
        """Counters for periodic reporting."""
        return {}


class SinkGroup(Sink):
    """Fan one row out to several sinks, isolating their failures.

    ClickHouse going down must not stop the CSV backup — that backup is the
    reason a ClickHouse outage is recoverable rather than a lost trading day.
    """

    name = "sinks"

    def __init__(self, sinks: Sequence[Sink]) -> None:
        self._sinks = list(sinks)

    def __len__(self) -> int:
        return len(self._sinks)

    @property
    def sinks(self) -> list[Sink]:
        return list(self._sinks)

    async def start(self) -> None:
        for sink in self._sinks:
            await sink.start()

    async def write(self, dataset: Dataset, row: Sequence[Any]) -> None:
        for sink in self._sinks:
            try:
                await sink.write(dataset, row)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("sink %s failed to accept a %s row", sink.name, dataset)

    async def flush(self) -> None:
        for sink in self._sinks:
            try:
                await sink.flush()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("sink %s failed to flush", sink.name)

    async def close(self) -> None:
        for sink in self._sinks:
            try:
                await sink.close()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("sink %s failed to close cleanly", sink.name)

    def stats(self) -> dict[str, int]:
        merged: dict[str, int] = {}
        for sink in self._sinks:
            for key, value in sink.stats().items():
                merged[f"{sink.name}_{key}"] = value
        return merged
