"""Shared fixtures."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from gdfl_feed.config import BackoffConfig, ClickHouseConfig, CsvConfig
from gdfl_feed.models import Dataset

MINIMAL_CONFIG = """
name: test

feed:
  url: ${GDFL_WS_URL:-ws://feed.invalid:4000/}

spot:
  enabled: true
  exchange: NSE_IDX
  symbol: NIFTY
  fallbacks:
    - { exchange: NFO, symbol: NIFTY }

options:
  exchange: NFO
  product: NIFTY
  strike_radius: 200
  strike_step: 50
  expiry: nearest
  max_symbols: 10

clickhouse:
  enabled: true
  host: ${CLICKHOUSE_HOST:-localhost}
  tables:
    spot_tick: t_spot_tick
    option_tick: t_option_tick
    spot_bar: t_spot_bar
    option_bar: t_option_bar

csv:
  enabled: true
  directory: ./data
  prefix: test
"""


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """A predictable environment: credentials present, overrides absent."""
    for name in (
        "GDFL_WS_URL",
        "GDFL_VERIFY_TLS",
        "CLICKHOUSE_HOST",
        "CLICKHOUSE_PORT",
        "CLICKHOUSE_USER",
        "CLICKHOUSE_DATABASE",
        "CLICKHOUSE_SECURE",
        "LOG_LEVEL",
        "LOG_FORMAT",
        "DATA_DIR",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GDFL_API_KEY", "test-key")
    monkeypatch.setenv("CLICKHOUSE_PASSWORD", "test-password")


@pytest.fixture
def config_file(tmp_path: Path, clean_env: None) -> Path:
    path = tmp_path / "test.yaml"
    path.write_text(MINIMAL_CONFIG, encoding="utf-8")
    return path


@pytest.fixture
def clickhouse_config() -> Callable[..., ClickHouseConfig]:
    """Build a ClickHouseConfig with small, test-friendly batching thresholds."""

    def build(**overrides: Any) -> ClickHouseConfig:
        defaults: dict[str, Any] = {
            "enabled": True,
            "host": "localhost",
            "port": 8123,
            "username": "default",
            "password": "",
            "database": "default",
            "secure": False,
            "connect_timeout": 10.0,
            "tables": {ds: f"t_{ds.value}" for ds in Dataset},
            "batch_rows": 3,
            "batch_seconds": 60.0,
            "max_buffered_rows": 10,
            "insert_retries": 1,
            "retry_backoff": BackoffConfig(initial_seconds=0.0, max_seconds=0.0),
        }
        defaults.update(overrides)
        return ClickHouseConfig(**defaults)

    return build


@pytest.fixture
def csv_config() -> Callable[..., CsvConfig]:
    """Build a CsvConfig with background flushing disabled."""

    def build(directory: Path, **overrides: Any) -> CsvConfig:
        defaults: dict[str, Any] = {
            "enabled": True,
            "directory": directory,
            "prefix": "test",
            "rotate_daily": True,
            "flush_seconds": 0.0,  # no background task; tests flush explicitly
        }
        defaults.update(overrides)
        return CsvConfig(**defaults)

    return build
