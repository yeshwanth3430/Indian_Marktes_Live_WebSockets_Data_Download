"""Typed, environment-aware configuration.

Layout of a deployment is described by a YAML file (see ``config/``); anything
secret or host-specific comes from the environment. Two rules keep the YAML safe
to commit to a public repository:

1. ``${VAR}`` and ``${VAR:-default}`` placeholders in YAML values are expanded
   from the environment before parsing, so endpoints and hostnames stay external.
2. Credentials are never read from YAML at all. The API key and the ClickHouse
   password are pulled straight from the environment by :func:`load_config`.

Everything is validated up front and frozen, so a misconfigured deployment fails
at startup with a precise message rather than at 09:15 on the first tick.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from .errors import ConfigError
from .models import Dataset, InstrumentRef

ENV_API_KEY = "GDFL_API_KEY"
ENV_CH_PASSWORD = "CLICKHOUSE_PASSWORD"

_PLACEHOLDER = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")

# Backticks are excluded so a table name can never break out of its quoting.
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]*$")


# ── environment plumbing ──────────────────────────────────────────────────────


def load_dotenv(path: str | Path = ".env", *, override: bool = False) -> None:
    """Load ``KEY=value`` pairs from a dotenv file into :data:`os.environ`.

    A missing file is not an error — in production the environment is normally
    populated by systemd, ECS, or Kubernetes rather than by a file. Existing
    variables win unless ``override`` is set, so a real environment is never
    silently replaced by a stale local file.
    """
    dotenv = Path(path)
    if not dotenv.is_file():
        return

    for raw_line in dotenv.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, sep, value = line.partition("=")
        if not sep:
            continue
        key = key.strip()
        value = value.strip().strip("'\"")
        if key and (override or key not in os.environ):
            os.environ[key] = value


def _expand(value: str, *, where: str) -> str:
    """Substitute ``${VAR}`` / ``${VAR:-default}`` from the environment."""

    def replace(match: re.Match[str]) -> str:
        name, default = match.group(1), match.group(2)
        resolved = os.getenv(name)
        if resolved is None:
            if default is None:
                raise ConfigError(
                    f"{where}: environment variable {name!r} is referenced but not set"
                )
            return default
        return resolved

    return _PLACEHOLDER.sub(replace, value)


def _expand_tree(node: Any, *, where: str = "config") -> Any:
    """Recursively expand placeholders through a parsed YAML document."""
    if isinstance(node, str):
        return _expand(node, where=where)
    if isinstance(node, dict):
        return {k: _expand_tree(v, where=f"{where}.{k}") for k, v in node.items()}
    if isinstance(node, list):
        return [_expand_tree(v, where=f"{where}[{i}]") for i, v in enumerate(node)]
    return node


# ── scalar coercion ───────────────────────────────────────────────────────────


def _section(data: dict[str, Any], key: str, *, where: str) -> dict[str, Any]:
    value = data.get(key, {})
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{where}.{key}: expected a mapping, got {type(value).__name__}")
    return value


def _str(data: dict[str, Any], key: str, *, where: str, default: str | None = None) -> str:
    value = data.get(key, default)
    if value is None:
        raise ConfigError(f"{where}.{key} is required")
    text = str(value).strip()
    if not text:
        raise ConfigError(f"{where}.{key} must not be empty")
    return text


def _bool(data: dict[str, Any], key: str, *, where: str, default: bool) -> bool:
    value = data.get(key, default)
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"{where}.{key}: expected a boolean, got {value!r}")


def _int(
    data: dict[str, Any],
    key: str,
    *,
    where: str,
    default: int,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    raw = data.get(key, default)
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{where}.{key}: expected an integer, got {raw!r}") from exc
    if minimum is not None and value < minimum:
        raise ConfigError(f"{where}.{key}: must be >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise ConfigError(f"{where}.{key}: must be <= {maximum}, got {value}")
    return value


def _float(
    data: dict[str, Any],
    key: str,
    *,
    where: str,
    default: float,
    minimum: float | None = None,
) -> float:
    raw = data.get(key, default)
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{where}.{key}: expected a number, got {raw!r}") from exc
    if minimum is not None and value < minimum:
        raise ConfigError(f"{where}.{key}: must be >= {minimum}, got {value}")
    return value


def quote_identifier(name: str) -> str:
    """Backtick-quote a ClickHouse identifier after validating it.

    Table names are configuration, not user input, but they still reach the
    server inside a statement — validating them keeps that boundary honest and
    permits the hyphenated legacy names (``gdfl-spot-sec``) that must stay quoted.
    """
    if not _IDENTIFIER.match(name):
        raise ConfigError(
            f"invalid ClickHouse identifier {name!r}: expected letters, digits, "
            "'_', '-' or '.', starting with a letter or '_'"
        )
    return f"`{name}`"


# ── configuration sections ────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class BackoffConfig:
    """Exponential backoff with a ceiling, used for reconnects and retries."""

    initial_seconds: float = 1.0
    max_seconds: float = 60.0
    multiplier: float = 2.0

    def delay_for(self, attempt: int) -> float:
        """Delay before ``attempt`` (1-based), capped at :attr:`max_seconds`."""
        exponent = max(0, attempt - 1)
        return min(self.initial_seconds * (self.multiplier**exponent), self.max_seconds)


@dataclass(frozen=True, slots=True)
class FeedConfig:
    """GDFL WebSocket transport settings."""

    url: str
    verify_tls: bool = True
    open_timeout: float = 20.0
    recv_timeout: float = 5.0
    request_timeout: float = 15.0
    spot_probe_timeout: float = 15.0
    max_message_bytes: int = 100 * 1024 * 1024
    subscribe_interval: float = 0.02
    reconnect: BackoffConfig = field(default_factory=BackoffConfig)

    @property
    def is_tls(self) -> bool:
        return self.url.lower().startswith("wss://")


@dataclass(frozen=True, slots=True)
class SpotConfig:
    """The index whose spot level anchors the option chain."""

    enabled: bool
    primary: InstrumentRef
    fallbacks: tuple[InstrumentRef, ...] = ()

    @property
    def candidates(self) -> tuple[InstrumentRef, ...]:
        """Primary first, then fallbacks, with duplicates removed."""
        seen: dict[tuple[str, str], InstrumentRef] = {}
        for ref in (self.primary, *self.fallbacks):
            seen.setdefault((ref.exchange.upper(), ref.symbol.upper()), ref)
        return tuple(seen.values())


@dataclass(frozen=True, slots=True)
class OptionsConfig:
    """Which slice of the option chain to subscribe to."""

    exchange: str
    product: str
    strike_radius: float
    strike_step: float
    #: ``None`` selects the nearest expiry that has not passed.
    expiry: date | None
    max_symbols: int


@dataclass(frozen=True, slots=True)
class ClickHouseConfig:
    """Connection, table mapping, and write-batching policy."""

    enabled: bool
    host: str
    port: int
    username: str
    password: str
    database: str
    secure: bool
    connect_timeout: float
    tables: dict[Dataset, str]
    batch_rows: int
    batch_seconds: float
    max_buffered_rows: int
    insert_retries: int
    retry_backoff: BackoffConfig

    def table_for(self, dataset: Dataset) -> str:
        return self.tables[dataset]


@dataclass(frozen=True, slots=True)
class CsvConfig:
    """Local append-only backup of every record."""

    enabled: bool
    directory: Path
    prefix: str
    rotate_daily: bool
    flush_seconds: float


@dataclass(frozen=True, slots=True)
class AppConfig:
    """A fully validated deployment: one index, one WebSocket session."""

    name: str
    api_key: str
    feed: FeedConfig
    spot: SpotConfig
    options: OptionsConfig
    clickhouse: ClickHouseConfig
    csv: CsvConfig
    log_level: str
    log_format: str
    stats_interval_seconds: float

    def describe(self) -> str:
        """A one-screen, credential-free summary for the startup banner."""
        expiry = self.options.expiry.isoformat() if self.options.expiry else "nearest"
        spot = str(self.spot.primary) if self.spot.enabled else "disabled"
        tables = ", ".join(f"{ds}→{name}" for ds, name in self.clickhouse.tables.items())
        return "\n".join(
            [
                f"profile      : {self.name}",
                f"feed         : {self.feed.url}",
                f"spot         : {spot}",
                f"options      : {self.options.exchange}/{self.options.product} "
                f"±{self.options.strike_radius:.0f} step {self.options.strike_step:.0f} "
                f"expiry {expiry} (max {self.options.max_symbols} symbols)",
                f"clickhouse   : {'enabled' if self.clickhouse.enabled else 'disabled'} "
                f"{self.clickhouse.host}:{self.clickhouse.port}/{self.clickhouse.database}",
                f"tables       : {tables}",
                f"csv          : {'enabled' if self.csv.enabled else 'disabled'} "
                f"{self.csv.directory}",
            ]
        )


# ── parsing ───────────────────────────────────────────────────────────────────


def _parse_backoff(data: dict[str, Any], *, where: str) -> BackoffConfig:
    return BackoffConfig(
        initial_seconds=_float(data, "initial_seconds", where=where, default=1.0, minimum=0.0),
        max_seconds=_float(data, "max_seconds", where=where, default=60.0, minimum=0.0),
        multiplier=_float(data, "multiplier", where=where, default=2.0, minimum=1.0),
    )


def _parse_instrument(data: Any, *, where: str) -> InstrumentRef:
    if not isinstance(data, dict):
        raise ConfigError(f"{where}: expected a mapping with 'exchange' and 'symbol'")
    return InstrumentRef(
        exchange=_str(data, "exchange", where=where).upper(),
        symbol=_str(data, "symbol", where=where),
    )


def _parse_expiry(raw: Any, *, where: str) -> date | None:
    """Accept ``nearest``/empty for auto-selection, or an ISO ``YYYY-MM-DD`` date."""
    if raw is None:
        return None
    if isinstance(raw, date):
        return raw
    text = str(raw).strip()
    if not text or text.lower() in ("nearest", "auto"):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ConfigError(
            f"{where}.expiry: expected 'nearest' or an ISO date (YYYY-MM-DD), got {text!r}"
        ) from exc


def _parse_tables(data: dict[str, Any], *, where: str) -> dict[Dataset, str]:
    tables: dict[Dataset, str] = {}
    for dataset in Dataset:
        name = data.get(dataset.value)
        if name is None:
            raise ConfigError(f"{where}.{dataset.value} is required")
        text = str(name).strip()
        quote_identifier(text)  # validate now, not on the first insert
        tables[dataset] = text
    return tables


def _parse_clickhouse(data: dict[str, Any], *, where: str) -> ClickHouseConfig:
    return ClickHouseConfig(
        enabled=_bool(data, "enabled", where=where, default=True),
        host=_str(data, "host", where=where, default="localhost"),
        port=_int(data, "port", where=where, default=8123, minimum=1, maximum=65535),
        username=_str(data, "username", where=where, default="default"),
        # Read from the environment only — never from the committed YAML.
        password=os.getenv(ENV_CH_PASSWORD, ""),
        database=_str(data, "database", where=where, default="default"),
        secure=_bool(data, "secure", where=where, default=False),
        connect_timeout=_float(data, "connect_timeout", where=where, default=10.0, minimum=0.1),
        tables=_parse_tables(_section(data, "tables", where=where), where=f"{where}.tables"),
        batch_rows=_int(data, "batch_rows", where=where, default=500, minimum=1),
        batch_seconds=_float(data, "batch_seconds", where=where, default=2.0, minimum=0.1),
        max_buffered_rows=_int(data, "max_buffered_rows", where=where, default=200_000, minimum=1),
        insert_retries=_int(data, "insert_retries", where=where, default=3, minimum=0),
        retry_backoff=_parse_backoff(
            _section(data, "retry_backoff", where=where), where=f"{where}.retry_backoff"
        ),
    )


def load_config(path: str | Path, *, env_file: str | Path | None = ".env") -> AppConfig:
    """Read, expand, validate, and freeze the configuration at ``path``.

    Raises:
        ConfigError: if the file is unreadable, malformed, or incomplete, or if a
            required credential is absent from the environment.
    """
    if env_file is not None:
        load_dotenv(env_file)

    config_path = Path(path)
    try:
        raw_text = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read config file {config_path}: {exc}") from exc

    try:
        parsed = yaml.safe_load(raw_text) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"{config_path}: invalid YAML: {exc}") from exc

    if not isinstance(parsed, dict):
        raise ConfigError(f"{config_path}: top level must be a mapping")

    data = _expand_tree(parsed, where=config_path.name)

    api_key = os.getenv(ENV_API_KEY, "").strip()
    if not api_key:
        raise ConfigError(
            f"{ENV_API_KEY} is not set. Copy .env.example to .env and fill it in, "
            "or export the variable in your deployment environment."
        )

    feed_data = _section(data, "feed", where="config")
    feed = FeedConfig(
        url=_str(feed_data, "url", where="feed").rstrip("?&"),
        verify_tls=_bool(feed_data, "verify_tls", where="feed", default=True),
        open_timeout=_float(feed_data, "open_timeout", where="feed", default=20.0, minimum=0.1),
        recv_timeout=_float(feed_data, "recv_timeout", where="feed", default=5.0, minimum=0.1),
        request_timeout=_float(
            feed_data, "request_timeout", where="feed", default=15.0, minimum=0.1
        ),
        spot_probe_timeout=_float(
            feed_data, "spot_probe_timeout", where="feed", default=15.0, minimum=0.1
        ),
        max_message_bytes=_int(
            feed_data, "max_message_bytes", where="feed", default=100 * 1024 * 1024, minimum=1024
        ),
        subscribe_interval=_float(
            feed_data, "subscribe_interval", where="feed", default=0.02, minimum=0.0
        ),
        reconnect=_parse_backoff(
            _section(feed_data, "reconnect", where="feed"), where="feed.reconnect"
        ),
    )
    if not feed.url.lower().startswith(("ws://", "wss://")):
        raise ConfigError(f"feed.url must start with ws:// or wss://, got {feed.url!r}")

    spot_data = _section(data, "spot", where="config")
    spot = SpotConfig(
        enabled=_bool(spot_data, "enabled", where="spot", default=True),
        primary=_parse_instrument(
            {
                "exchange": _str(spot_data, "exchange", where="spot"),
                "symbol": _str(spot_data, "symbol", where="spot"),
            },
            where="spot",
        ),
        fallbacks=tuple(
            _parse_instrument(item, where=f"spot.fallbacks[{i}]")
            for i, item in enumerate(spot_data.get("fallbacks") or [])
        ),
    )

    options_data = _section(data, "options", where="config")
    options = OptionsConfig(
        exchange=_str(options_data, "exchange", where="options").upper(),
        product=_str(options_data, "product", where="options").upper(),
        strike_radius=_float(
            options_data, "strike_radius", where="options", default=1000.0, minimum=0.0
        ),
        strike_step=_float(
            options_data, "strike_step", where="options", default=50.0, minimum=0.01
        ),
        expiry=_parse_expiry(options_data.get("expiry"), where="options"),
        max_symbols=_int(options_data, "max_symbols", where="options", default=100, minimum=1),
    )

    clickhouse = _parse_clickhouse(_section(data, "clickhouse", where="config"), where="clickhouse")

    csv_data = _section(data, "csv", where="config")
    csv = CsvConfig(
        enabled=_bool(csv_data, "enabled", where="csv", default=True),
        directory=Path(_str(csv_data, "directory", where="csv", default="./data")).expanduser(),
        prefix=_str(csv_data, "prefix", where="csv", default=_str(data, "name", where="config")),
        rotate_daily=_bool(csv_data, "rotate_daily", where="csv", default=True),
        flush_seconds=_float(csv_data, "flush_seconds", where="csv", default=2.0, minimum=0.0),
    )

    runtime = _section(data, "runtime", where="config")
    config = AppConfig(
        name=_str(data, "name", where="config"),
        api_key=api_key,
        feed=feed,
        spot=spot,
        options=options,
        clickhouse=clickhouse,
        csv=csv,
        log_level=_str(runtime, "log_level", where="runtime", default="INFO").upper(),
        log_format=_str(runtime, "log_format", where="runtime", default="text").lower(),
        stats_interval_seconds=_float(
            runtime, "stats_interval_seconds", where="runtime", default=60.0, minimum=0.0
        ),
    )

    if config.log_format not in ("text", "json"):
        raise ConfigError(f"runtime.log_format must be 'text' or 'json', got {config.log_format!r}")
    if not config.clickhouse.enabled and not config.csv.enabled:
        raise ConfigError("both clickhouse and csv sinks are disabled — nothing would be stored")

    return config
