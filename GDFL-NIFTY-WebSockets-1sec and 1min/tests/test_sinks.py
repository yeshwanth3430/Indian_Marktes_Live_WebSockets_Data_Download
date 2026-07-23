"""Sink behaviour: CSV durability and ClickHouse batching."""

from __future__ import annotations

import csv
from collections.abc import Callable, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest

from gdfl_feed.config import ClickHouseConfig, CsvConfig
from gdfl_feed.models import COLUMNS, Dataset
from gdfl_feed.sinks.base import Sink, SinkGroup
from gdfl_feed.sinks.clickhouse import ClickHouseSink
from gdfl_feed.sinks.csv_sink import CsvSink

ROW = [datetime(2026, 5, 7, 9, 30), "NIFTY", 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0]

CsvConfigFactory = Callable[..., CsvConfig]
ClickHouseConfigFactory = Callable[..., ClickHouseConfig]


class TestCsvSink:
    async def test_writes_a_header_then_rows(
        self, tmp_path: Path, csv_config: CsvConfigFactory
    ) -> None:
        sink = CsvSink(csv_config(tmp_path))
        await sink.start()
        await sink.write(Dataset.SPOT_TICK, ROW)
        await sink.close()

        path = tmp_path / f"test_spot_tick_{date.today().isoformat()}.csv"
        rows = list(csv.reader(path.open(encoding="utf-8")))

        assert rows[0] == list(COLUMNS[Dataset.SPOT_TICK])
        assert rows[1][0] == "2026-05-07 09:30:00"
        assert rows[1][1] == "NIFTY"

    async def test_restart_appends_instead_of_truncating(
        self, tmp_path: Path, csv_config: CsvConfigFactory
    ) -> None:
        # The original scripts opened with "w", so a restart erased the session.
        for _ in range(2):
            sink = CsvSink(csv_config(tmp_path))
            await sink.start()
            await sink.write(Dataset.SPOT_TICK, ROW)
            await sink.close()

        path = tmp_path / f"test_spot_tick_{date.today().isoformat()}.csv"
        rows = list(csv.reader(path.open(encoding="utf-8")))

        assert len(rows) == 3, "expected one header and two data rows"
        assert rows.count(list(COLUMNS[Dataset.SPOT_TICK])) == 1

    async def test_each_dataset_gets_its_own_file(
        self, tmp_path: Path, csv_config: CsvConfigFactory
    ) -> None:
        sink = CsvSink(csv_config(tmp_path))
        await sink.start()
        await sink.write(Dataset.SPOT_TICK, ROW)
        await sink.write(Dataset.SPOT_BAR, ROW[:7])
        await sink.close()

        names = {path.name for path in tmp_path.glob("*.csv")}

        assert any("spot_tick" in name for name in names)
        assert any("spot_bar" in name for name in names)

    async def test_rotation_can_be_disabled(
        self, tmp_path: Path, csv_config: CsvConfigFactory
    ) -> None:
        sink = CsvSink(csv_config(tmp_path, rotate_daily=False))
        await sink.start()
        await sink.write(Dataset.SPOT_TICK, ROW)
        await sink.close()

        assert (tmp_path / "test_spot_tick.csv").exists()

    async def test_creates_a_missing_directory(
        self, tmp_path: Path, csv_config: CsvConfigFactory
    ) -> None:
        target = tmp_path / "nested" / "data"
        sink = CsvSink(csv_config(target))
        await sink.start()
        await sink.write(Dataset.SPOT_TICK, ROW)
        await sink.close()

        assert target.is_dir()
        assert sink.stats()["written"] == 1

    async def test_dates_are_rendered_iso(
        self, tmp_path: Path, csv_config: CsvConfigFactory
    ) -> None:
        sink = CsvSink(csv_config(tmp_path))
        await sink.start()
        await sink.write(
            Dataset.OPTION_TICK,
            [datetime(2026, 5, 7, 9, 30), "SYM", date(2026, 5, 7), *([0] * 16)],
        )
        await sink.close()

        path = next(tmp_path.glob("*option_tick*.csv"))
        rows = list(csv.reader(path.open(encoding="utf-8")))

        assert rows[1][2] == "2026-05-07"


class FakeClient:
    """Stands in for the ClickHouse driver, recording or failing inserts."""

    def __init__(self, fail_times: int = 0) -> None:
        self.batches: list[tuple[str, list[Sequence[Any]]]] = []
        self.fail_times = fail_times
        self.closed = False

    def insert(self, table: str, batch: list[Sequence[Any]], column_names: list[str]) -> None:
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("simulated insert failure")
        self.batches.append((table, list(batch)))

    def close(self) -> None:
        self.closed = True


def make_sink(
    monkeypatch: pytest.MonkeyPatch,
    config: ClickHouseConfig,
    client: FakeClient,
) -> ClickHouseSink:
    sink = ClickHouseSink(config)
    monkeypatch.setattr(sink, "_connect", lambda: client)
    return sink


class TestClickHouseSink:
    async def test_buffers_until_the_batch_is_full(
        self, monkeypatch: pytest.MonkeyPatch, clickhouse_config: ClickHouseConfigFactory
    ) -> None:
        client = FakeClient()
        sink = make_sink(monkeypatch, clickhouse_config(), client)
        await sink.start()
        try:
            for _ in range(2):  # batch_rows is 3
                await sink.write(Dataset.SPOT_TICK, ROW)

            assert client.batches == []
            assert sink.stats()["buffered"] == 2
        finally:
            await sink.close()

    async def test_flush_sends_one_insert_per_dataset(
        self, monkeypatch: pytest.MonkeyPatch, clickhouse_config: ClickHouseConfigFactory
    ) -> None:
        client = FakeClient()
        sink = make_sink(monkeypatch, clickhouse_config(), client)
        await sink.start()
        try:
            for _ in range(5):
                await sink.write(Dataset.SPOT_TICK, ROW)
            await sink.flush()

            assert len(client.batches) == 1
            table, batch = client.batches[0]
            assert table == "`t_spot_tick`"
            assert len(batch) == 5
            assert sink.stats()["written"] == 5
            assert sink.stats()["buffered"] == 0
        finally:
            await sink.close()

    async def test_closing_flushes_what_is_buffered(
        self, monkeypatch: pytest.MonkeyPatch, clickhouse_config: ClickHouseConfigFactory
    ) -> None:
        client = FakeClient()
        sink = make_sink(monkeypatch, clickhouse_config(), client)
        await sink.start()
        await sink.write(Dataset.SPOT_BAR, ROW[:7])
        await sink.close()

        assert len(client.batches) == 1
        assert client.closed is True

    async def test_retries_a_failing_insert(
        self, monkeypatch: pytest.MonkeyPatch, clickhouse_config: ClickHouseConfigFactory
    ) -> None:
        client = FakeClient(fail_times=1)
        sink = make_sink(monkeypatch, clickhouse_config(), client)
        await sink.start()
        try:
            await sink.write(Dataset.SPOT_TICK, ROW)
            await sink.flush()

            assert sink.stats()["written"] == 1
            assert sink.stats()["dropped"] == 0
        finally:
            await sink.close()

    async def test_gives_up_after_exhausting_retries(
        self, monkeypatch: pytest.MonkeyPatch, clickhouse_config: ClickHouseConfigFactory
    ) -> None:
        client = FakeClient(fail_times=99)
        sink = make_sink(monkeypatch, clickhouse_config(), client)
        await sink.start()
        try:
            await sink.write(Dataset.SPOT_TICK, ROW)
            await sink.flush()

            assert sink.stats()["dropped"] == 1
            assert sink.stats()["failed_batches"] == 1
            assert sink.stats()["buffered"] == 0, "a failed batch must not be retained forever"
        finally:
            await sink.close()

    async def test_sheds_the_oldest_rows_when_the_buffer_is_full(
        self, monkeypatch: pytest.MonkeyPatch, clickhouse_config: ClickHouseConfigFactory
    ) -> None:
        client = FakeClient()
        # batch_rows is high and batch_seconds long, so the flush task will not
        # fire during the test and writes accumulate up to the memory ceiling.
        config = clickhouse_config(batch_rows=1000, max_buffered_rows=10)
        sink = make_sink(monkeypatch, config, client)
        await sink.start()
        try:
            for _ in range(15):
                await sink.write(Dataset.SPOT_TICK, ROW)

            assert sink.stats()["buffered"] == 10
            assert sink.stats()["dropped"] == 5
        finally:
            await sink.close()


class FailingSink(Sink):
    name = "failing"

    async def write(self, dataset: Dataset, row: Sequence[Any]) -> None:
        raise RuntimeError("boom")


class RecordingSink(Sink):
    name = "recording"

    def __init__(self) -> None:
        self.rows: list[tuple[Dataset, Sequence[Any]]] = []

    async def write(self, dataset: Dataset, row: Sequence[Any]) -> None:
        self.rows.append((dataset, row))

    def stats(self) -> dict[str, int]:
        return {"written": len(self.rows)}


class TestSinkGroup:
    async def test_one_failing_sink_does_not_starve_the_others(self) -> None:
        recording = RecordingSink()
        group = SinkGroup([FailingSink(), recording])

        await group.write(Dataset.SPOT_TICK, ROW)

        assert recording.rows == [(Dataset.SPOT_TICK, ROW)]

    async def test_stats_are_namespaced_per_sink(self) -> None:
        recording = RecordingSink()
        group = SinkGroup([recording])
        await group.write(Dataset.SPOT_TICK, ROW)

        assert group.stats() == {"recording_written": 1}
