"""Storage backends for market records."""

from __future__ import annotations

import logging

from ..config import AppConfig
from ..errors import ConfigError
from .base import Sink, SinkGroup
from .clickhouse import ClickHouseSink, create_clickhouse_sink, open_client
from .csv_sink import CsvSink, create_csv_sink

log = logging.getLogger(__name__)

__all__ = [
    "ClickHouseSink",
    "CsvSink",
    "Sink",
    "SinkGroup",
    "build_sinks",
    "create_clickhouse_sink",
    "create_csv_sink",
    "open_client",
]


async def build_sinks(config: AppConfig) -> SinkGroup:
    """Start every configured sink and group them behind one interface.

    Raises:
        ConfigError: if nothing could be started — running a feed that stores
            nothing is always a misconfiguration, never a degraded mode.
    """
    sinks: list[Sink] = []

    csv_sink = await create_csv_sink(config.csv)
    if csv_sink is not None:
        sinks.append(csv_sink)

    clickhouse_sink = await create_clickhouse_sink(config.clickhouse)
    if clickhouse_sink is not None:
        sinks.append(clickhouse_sink)

    if not sinks:
        raise ConfigError("no sink could be started — refusing to run without storage")

    return SinkGroup(sinks)
