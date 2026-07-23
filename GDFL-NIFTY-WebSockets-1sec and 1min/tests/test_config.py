"""Configuration loading, environment expansion, and validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from gdfl_feed.config import BackoffConfig, load_config, load_dotenv, quote_identifier
from gdfl_feed.errors import ConfigError
from gdfl_feed.models import Dataset


def test_loads_defaults(config_file: Path) -> None:
    config = load_config(config_file, env_file=None)

    assert config.name == "test"
    assert config.api_key == "test-key"
    assert config.feed.url == "ws://feed.invalid:4000/"
    assert config.options.expiry is None  # "nearest"
    assert config.clickhouse.batch_rows == 500
    assert config.csv.rotate_daily is True
    assert config.log_level == "INFO"


def test_secrets_come_only_from_the_environment(config_file: Path) -> None:
    config = load_config(config_file, env_file=None)

    assert config.clickhouse.password == "test-password"
    assert "test-password" not in config_file.read_text(encoding="utf-8")
    assert "test-key" not in config_file.read_text(encoding="utf-8")


def test_missing_api_key_is_rejected(config_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GDFL_API_KEY", raising=False)

    with pytest.raises(ConfigError, match="GDFL_API_KEY"):
        load_config(config_file, env_file=None)


def test_environment_placeholders_are_expanded(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GDFL_WS_URL", "wss://live.example.com:8443/")
    monkeypatch.setenv("CLICKHOUSE_HOST", "clickhouse.internal")

    config = load_config(config_file, env_file=None)

    assert config.feed.url == "wss://live.example.com:8443/"
    assert config.feed.is_tls is True
    assert config.clickhouse.host == "clickhouse.internal"


def test_placeholder_without_default_must_be_set(tmp_path: Path, clean_env: None) -> None:
    path = tmp_path / "bad.yaml"
    path.write_text("name: x\nfeed:\n  url: ${DEFINITELY_UNSET_VAR}\n", encoding="utf-8")

    with pytest.raises(ConfigError, match="DEFINITELY_UNSET_VAR"):
        load_config(path, env_file=None)


def test_all_four_tables_are_required(tmp_path: Path, config_file: Path) -> None:
    text = config_file.read_text(encoding="utf-8").replace("    option_bar: t_option_bar\n", "")
    path = tmp_path / "partial.yaml"
    path.write_text(text, encoding="utf-8")

    with pytest.raises(ConfigError, match="option_bar"):
        load_config(path, env_file=None)


def test_both_sinks_disabled_is_rejected(tmp_path: Path, config_file: Path) -> None:
    text = (
        config_file.read_text(encoding="utf-8")
        .replace("clickhouse:\n  enabled: true", "clickhouse:\n  enabled: false")
        .replace("csv:\n  enabled: true", "csv:\n  enabled: false")
    )
    path = tmp_path / "nosink.yaml"
    path.write_text(text, encoding="utf-8")

    with pytest.raises(ConfigError, match="nothing would be stored"):
        load_config(path, env_file=None)


def test_explicit_expiry_is_parsed(tmp_path: Path, config_file: Path) -> None:
    text = config_file.read_text(encoding="utf-8").replace("expiry: nearest", "expiry: 2026-05-07")
    path = tmp_path / "expiry.yaml"
    path.write_text(text, encoding="utf-8")

    config = load_config(path, env_file=None)

    assert config.options.expiry is not None
    assert config.options.expiry.isoformat() == "2026-05-07"


def test_bad_expiry_is_rejected(tmp_path: Path, config_file: Path) -> None:
    text = config_file.read_text(encoding="utf-8").replace("expiry: nearest", "expiry: 07.05.2026")
    path = tmp_path / "badexpiry.yaml"
    path.write_text(text, encoding="utf-8")

    with pytest.raises(ConfigError, match="ISO date"):
        load_config(path, env_file=None)


def test_describe_never_leaks_credentials(config_file: Path) -> None:
    config = load_config(config_file, env_file=None)
    described = config.describe()

    assert "test-key" not in described
    assert "test-password" not in described


@pytest.mark.parametrize("name", ["gdfl-spot-sec", "gdfl_spot_sec", "db.table", "_x1"])
def test_valid_identifiers_are_quoted(name: str) -> None:
    assert quote_identifier(name) == f"`{name}`"


@pytest.mark.parametrize(
    "name",
    ["bad`name", "drop table x", "1table", "", "a;b", "tbl`) DROP TABLE t --"],
)
def test_invalid_identifiers_are_rejected(name: str) -> None:
    with pytest.raises(ConfigError):
        quote_identifier(name)


def test_table_mapping_covers_every_dataset(config_file: Path) -> None:
    config = load_config(config_file, env_file=None)

    assert set(config.clickhouse.tables) == set(Dataset)


class TestBackoff:
    def test_grows_exponentially(self) -> None:
        backoff = BackoffConfig(initial_seconds=1.0, max_seconds=60.0, multiplier=2.0)

        assert [backoff.delay_for(n) for n in (1, 2, 3, 4)] == [1.0, 2.0, 4.0, 8.0]

    def test_is_capped(self) -> None:
        backoff = BackoffConfig(initial_seconds=1.0, max_seconds=10.0, multiplier=2.0)

        assert backoff.delay_for(20) == 10.0


class TestDotenv:
    def test_parses_and_does_not_override(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        env = tmp_path / ".env"
        env.write_text(
            '# comment\nexport FOO="from-file"\nBAR=plain\nEXISTING=from-file\n', encoding="utf-8"
        )
        monkeypatch.delenv("FOO", raising=False)
        monkeypatch.delenv("BAR", raising=False)
        monkeypatch.setenv("EXISTING", "from-environment")

        load_dotenv(env)

        import os

        assert os.environ["FOO"] == "from-file"
        assert os.environ["BAR"] == "plain"
        assert os.environ["EXISTING"] == "from-environment"

    def test_missing_file_is_not_an_error(self, tmp_path: Path) -> None:
        load_dotenv(tmp_path / "absent")
