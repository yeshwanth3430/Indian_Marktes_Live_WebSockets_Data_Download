"""Log formatting.

Structured fields must survive in both formats: the periodic throughput report
carries all of its numbers in ``extra=``, so a formatter that drops them turns
the most useful line in the log into the bare word "throughput".
"""

from __future__ import annotations

import json
import logging

import pytest

from gdfl_feed.logging_setup import JsonFormatter, TextFormatter, configure_logging


def record(message: str = "throughput", **extras: object) -> logging.LogRecord:
    entry = logging.LogRecord(
        name="gdfl_feed.pipeline",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=message,
        args=None,
        exc_info=None,
    )
    entry.__dict__.update(extras)
    return entry


class TestTextFormatter:
    def test_appends_extra_fields(self) -> None:
        formatter = TextFormatter(fmt="%(message)s")

        line = formatter.format(record(records=1234, records_per_s=41.2))

        assert line == "throughput  records=1234 records_per_s=41.2"

    def test_plain_records_are_unchanged(self) -> None:
        formatter = TextFormatter(fmt="%(message)s")

        assert formatter.format(record("authenticated")) == "authenticated"

    def test_internal_log_attributes_are_not_leaked(self) -> None:
        formatter = TextFormatter(fmt="%(message)s")

        line = formatter.format(record(count=1))

        assert "pathname" not in line
        assert "levelname" not in line


class TestJsonFormatter:
    def test_emits_one_object_per_line(self) -> None:
        payload = json.loads(JsonFormatter().format(record(records=7)))

        assert payload["message"] == "throughput"
        assert payload["level"] == "INFO"
        assert payload["logger"] == "gdfl_feed.pipeline"
        assert payload["records"] == 7

    def test_output_is_a_single_line(self) -> None:
        assert "\n" not in JsonFormatter().format(record(note="a\tb"))

    def test_unserialisable_values_do_not_raise(self) -> None:
        payload = json.loads(JsonFormatter().format(record(path=object())))

        assert isinstance(payload["path"], str)


class TestConfigureLogging:
    @pytest.mark.parametrize("fmt", ["text", "json"])
    def test_installs_exactly_one_handler(self, fmt: str) -> None:
        configure_logging(level="INFO", fmt=fmt)
        configure_logging(level="INFO", fmt=fmt)  # idempotent, not cumulative

        assert len(logging.getLogger().handlers) == 1

    def test_sets_the_requested_level(self) -> None:
        configure_logging(level="DEBUG", fmt="text")

        assert logging.getLogger().level == logging.DEBUG

    def test_quietens_noisy_dependencies(self) -> None:
        configure_logging(level="DEBUG", fmt="text")

        # Their failures are re-reported by us with context; the raw retry
        # chatter would otherwise duplicate every handled error.
        assert logging.getLogger("clickhouse_connect").level == logging.ERROR
        assert logging.getLogger("urllib3").level == logging.ERROR
        assert logging.getLogger("websockets").level == logging.WARNING
