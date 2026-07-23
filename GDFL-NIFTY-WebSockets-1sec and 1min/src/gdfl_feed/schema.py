"""Applying the ClickHouse DDL in ``schema/``.

The ``.sql`` files are the single source of truth for table structure. Each one
carries a ``$table`` placeholder that is filled from the profile's
``clickhouse.tables`` mapping, so the same DDL serves NIFTY, SENSEX, and any
index added later without being copied.

Every statement is ``CREATE TABLE IF NOT EXISTS``: applying the schema to a
populated database is a no-op, never destructive.
"""

from __future__ import annotations

import logging
from pathlib import Path
from string import Template

from .config import ClickHouseConfig
from .errors import ConfigError
from .models import Dataset

log = logging.getLogger(__name__)

#: Dataset → DDL file. Ordered as the files are numbered.
SCHEMA_FILES: dict[Dataset, str] = {
    Dataset.SPOT_TICK: "001_spot_tick.sql",
    Dataset.OPTION_TICK: "002_option_tick.sql",
    Dataset.SPOT_BAR: "003_spot_bar.sql",
    Dataset.OPTION_BAR: "004_option_bar.sql",
}


def resolve_schema_dir(explicit: str | Path | None = None) -> Path:
    """Locate the DDL directory.

    An explicit path must exist: silently falling back to a different directory
    would apply DDL the operator did not ask for. Without one, the checkout
    layout (``<repo>/schema``) and then the working directory are tried, which
    covers both ``pip install -e .`` and a plain ``git clone``.
    """
    if explicit is not None:
        path = Path(explicit)
        if not path.is_dir():
            raise ConfigError(f"schema directory does not exist: {path}")
        return path

    candidates = [Path(__file__).resolve().parents[2] / "schema", Path.cwd() / "schema"]
    for candidate in candidates:
        if candidate.is_dir():
            return candidate

    raise ConfigError(
        "could not locate the schema directory; pass --schema-dir explicitly "
        f"(looked in: {', '.join(str(c) for c in candidates)})"
    )


def render_statements(
    config: ClickHouseConfig, schema_dir: str | Path | None = None
) -> list[tuple[Dataset, str]]:
    """Return ``(dataset, sql)`` for every table, with names substituted."""
    directory = resolve_schema_dir(schema_dir)
    statements: list[tuple[Dataset, str]] = []

    for dataset, filename in SCHEMA_FILES.items():
        path = directory / filename
        if not path.is_file():
            raise ConfigError(f"missing DDL file: {path}")
        try:
            sql = Template(path.read_text(encoding="utf-8")).substitute(
                table=config.table_for(dataset)
            )
        except KeyError as exc:
            raise ConfigError(f"{path}: unknown placeholder {exc}") from exc
        statements.append((dataset, sql))

    return statements


def apply_schema(
    config: ClickHouseConfig,
    schema_dir: str | Path | None = None,
    *,
    dry_run: bool = False,
) -> None:
    """Create every configured table if it does not already exist."""
    statements = render_statements(config, schema_dir)

    if dry_run:
        for dataset, sql in statements:
            print(f"-- {dataset} → {config.table_for(dataset)}")
            print(sql.strip())
            print()
        return

    from .sinks import open_client  # imported late: keeps the driver optional

    client = open_client(config)
    try:
        for dataset, sql in statements:
            table = config.table_for(dataset)
            log.info("applying schema", extra={"dataset": dataset.value, "table": table})
            client.command(sql)
        log.info("schema applied to database %r", config.database)
    finally:
        client.close()
