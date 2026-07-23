"""The DDL files and the in-code column lists must not drift apart."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest

from gdfl_feed.config import ClickHouseConfig
from gdfl_feed.errors import ConfigError
from gdfl_feed.models import COLUMNS, Dataset
from gdfl_feed.schema import SCHEMA_FILES, render_statements, resolve_schema_dir

COLUMN_PATTERN = re.compile(r"^\s*`(\w+)`\s+", re.MULTILINE)

#: Server-maintained columns the sink never writes.
SERVER_MANAGED = {"ingested_at"}


@pytest.fixture
def config(clickhouse_config: Callable[..., ClickHouseConfig]) -> ClickHouseConfig:
    return clickhouse_config()


def test_schema_directory_is_discoverable() -> None:
    assert resolve_schema_dir().is_dir()


def test_unknown_schema_directory_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="schema directory"):
        resolve_schema_dir(tmp_path / "absent")


def test_every_dataset_has_a_ddl_file() -> None:
    directory = resolve_schema_dir()

    assert set(SCHEMA_FILES) == set(Dataset)
    for filename in SCHEMA_FILES.values():
        assert (directory / filename).is_file()


def test_table_names_are_substituted(config: ClickHouseConfig) -> None:
    for dataset, sql in render_statements(config):
        assert f"`{config.table_for(dataset)}`" in sql
        assert "$table" not in sql


def test_no_placeholder_is_left_unresolved(config: ClickHouseConfig) -> None:
    for _, sql in render_statements(config):
        assert "$" not in sql


@pytest.mark.parametrize("dataset", list(Dataset))
def test_ddl_columns_match_the_storage_contract(dataset: Dataset, config: ClickHouseConfig) -> None:
    sql = dict(render_statements(config))[dataset]
    body = sql[sql.index("(") : sql.index("ENGINE")]
    declared = [name for name in COLUMN_PATTERN.findall(body) if name not in SERVER_MANAGED]

    assert declared == list(COLUMNS[dataset]), (
        f"{dataset} DDL columns drifted from models.COLUMNS — "
        "inserts would land in the wrong columns"
    )


@pytest.mark.parametrize("dataset", list(Dataset))
def test_ddl_is_idempotent_and_partitioned(dataset: Dataset, config: ClickHouseConfig) -> None:
    sql = dict(render_statements(config))[dataset]

    assert "CREATE TABLE IF NOT EXISTS" in sql
    assert "PARTITION BY toYYYYMM" in sql
    assert "ORDER BY" in sql


def test_bar_tables_deduplicate_the_developing_minute(config: ClickHouseConfig) -> None:
    statements = dict(render_statements(config))

    for dataset in (Dataset.SPOT_BAR, Dataset.OPTION_BAR):
        assert "ReplacingMergeTree" in statements[dataset]
    for dataset in (Dataset.SPOT_TICK, Dataset.OPTION_TICK):
        assert "ENGINE = MergeTree" in statements[dataset]
