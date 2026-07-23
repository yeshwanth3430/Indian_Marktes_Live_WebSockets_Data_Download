"""Wire-format decoding and field coercion."""

from __future__ import annotations

from datetime import datetime

import pytest

from gdfl_feed import protocol


class TestDecode:
    def test_decodes_a_json_object(self) -> None:
        assert protocol.decode('{"MessageType":"Echo"}') == {"MessageType": "Echo"}

    @pytest.mark.parametrize("raw", ["not json", "[1,2,3]", '"a string"', "", "null"])
    def test_returns_none_for_anything_else(self, raw: str) -> None:
        assert protocol.decode(raw) is None


class TestNumericCoercion:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [(1.5, 1.5), ("2.25", 2.25), (3, 3.0), (None, 0.0), ("", 0.0), ("abc", 0.0)],
    )
    def test_as_float_tolerates_the_wire_format(self, value: object, expected: float) -> None:
        assert protocol.as_float({"x": value}, "x") == expected

    @pytest.mark.parametrize(
        ("value", "expected"),
        [(5, 5), ("7", 7), (9.9, 9), ("12.7", 12), (None, 0), ("", 0), ("abc", 0)],
    )
    def test_as_int_truncates(self, value: object, expected: int) -> None:
        assert protocol.as_int({"x": value}, "x") == expected

    def test_falls_back_through_alternative_keys(self) -> None:
        message = {"Close": None, "LastTradePrice": 101.5}

        assert protocol.as_float(message, "Close", "LastTradePrice") == 101.5

    def test_first_usable_key_wins(self) -> None:
        message = {"Close": 100.0, "LastTradePrice": 101.5}

        assert protocol.as_float(message, "Close", "LastTradePrice") == 100.0

    def test_uses_the_default_when_no_key_matches(self) -> None:
        assert protocol.as_float({}, "Missing", default=-1.0) == -1.0


class TestEpochToIst:
    def test_converts_utc_epoch_to_naive_ist(self) -> None:
        # 2026-05-07 04:00:00 UTC is 09:30:00 IST (UTC+5:30).
        assert protocol.epoch_to_ist(1_778_126_400) == datetime(2026, 5, 7, 9, 30, 0)

    def test_result_is_naive(self) -> None:
        assert protocol.epoch_to_ist(1_778_126_400).tzinfo is None

    @pytest.mark.parametrize("value", [0, None, "", "garbage", 1e30])
    def test_falls_back_to_now_for_unusable_input(self, value: object) -> None:
        fallback = datetime(2026, 5, 7, 12, 0, tzinfo=protocol.IST)

        result = protocol.epoch_to_ist(value, now=fallback)  # type: ignore[arg-type]

        assert result == datetime(2026, 5, 7, 12, 0)


class TestMessageHelpers:
    def test_reads_the_message_type(self) -> None:
        assert protocol.message_type({"MessageType": "RealtimeResult"}) == "RealtimeResult"
        assert protocol.message_type({}) == ""

    def test_strips_the_identifier(self) -> None:
        assert protocol.identifier({"InstrumentIdentifier": "  NIFTY  "}) == "NIFTY"
        assert protocol.identifier({"InstrumentIdentifier": None}) == ""

    def test_reads_instruments_under_either_key(self) -> None:
        assert protocol.instruments_of({"Result": [{"a": 1}]}) == [{"a": 1}]
        assert protocol.instruments_of({"Instruments": [{"b": 2}]}) == [{"b": 2}]
        assert protocol.instruments_of({}) == []
        assert protocol.instruments_of({"Result": "unexpected"}) == []

    def test_timestamp_prefers_the_trade_time(self) -> None:
        message = {"LastTradeTime": 1_778_126_400, "ServerTime": 1_778_130_000}

        assert protocol.timestamp_of(message) == datetime(2026, 5, 7, 9, 30, 0)


class TestRequests:
    def test_subscribe_encodes_the_unsubscribe_flag_as_a_string(self) -> None:
        import json

        subscribe = json.loads(protocol.realtime_request("NFO", "X"))
        unsubscribe = json.loads(protocol.realtime_request("NFO", "X", unsubscribe=True))

        assert subscribe["Unsubscribe"] == "false"
        assert unsubscribe["Unsubscribe"] == "true"

    def test_snapshot_defaults_to_one_minute_bars(self) -> None:
        import json

        request = json.loads(protocol.snapshot_request("NFO", "X"))

        assert request["Period"] == 1
        assert request["Periodicity"] == "MINUTE"

    def test_authenticate_carries_the_key(self) -> None:
        import json

        assert json.loads(protocol.authenticate_request("k"))["Password"] == "k"
