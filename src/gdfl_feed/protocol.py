"""GDFL wire protocol: message names, request builders, and field decoding.

Everything that knows the shape of a GDFL JSON message lives here, so the
transport (:mod:`gdfl_feed.client`) and the business logic
(:mod:`gdfl_feed.pipeline`) never parse raw fields themselves.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Final
from zoneinfo import ZoneInfo

IST: Final = ZoneInfo("Asia/Kolkata")
UTC: Final = ZoneInfo("UTC")


class MessageType:
    """``MessageType`` values exchanged with the GDFL server."""

    AUTHENTICATE = "Authenticate"
    AUTHENTICATE_RESULT = "AuthenticateResult"
    GET_INSTRUMENTS = "GetInstruments"
    INSTRUMENTS_RESULT = "InstrumentsResult"
    SUBSCRIBE_REALTIME = "SubscribeRealtime"
    SUBSCRIBE_SNAPSHOT = "SubscribeSnapshot"
    REALTIME_RESULT = "RealtimeResult"
    SNAPSHOT_RESULT = "SnapshotResult"
    REALTIME_SNAPSHOT_RESULT = "RealtimeSnapshotResult"
    ECHO = "Echo"


#: Snapshot results arrive under either name depending on server version.
SNAPSHOT_RESULTS: Final = frozenset(
    {MessageType.SNAPSHOT_RESULT, MessageType.REALTIME_SNAPSHOT_RESULT}
)

#: GDFL expiry format in the instrument master, e.g. ``07May2026``.
EXPIRY_FORMAT: Final = "%d%b%Y"


# ── request builders ──────────────────────────────────────────────────────────


def authenticate_request(api_key: str) -> str:
    return json.dumps({"MessageType": MessageType.AUTHENTICATE, "Password": api_key})


def instruments_request(exchange: str, product: str) -> str:
    return json.dumps(
        {
            "MessageType": MessageType.GET_INSTRUMENTS,
            "Exchange": exchange,
            "Product": product,
            "OnlyActive": True,
            "detailedInfo": False,
        }
    )


def realtime_request(exchange: str, symbol: str, *, unsubscribe: bool = False) -> str:
    return json.dumps(
        {
            "MessageType": MessageType.SUBSCRIBE_REALTIME,
            "Exchange": exchange,
            "InstrumentIdentifier": symbol,
            "Unsubscribe": "true" if unsubscribe else "false",
        }
    )


def snapshot_request(
    exchange: str,
    symbol: str,
    *,
    period: int = 1,
    periodicity: str = "MINUTE",
    unsubscribe: bool = False,
) -> str:
    return json.dumps(
        {
            "MessageType": MessageType.SUBSCRIBE_SNAPSHOT,
            "Exchange": exchange,
            "InstrumentIdentifier": symbol,
            "Period": period,
            "Periodicity": periodicity,
            "Unsubscribe": "true" if unsubscribe else "false",
        }
    )


def echo_reply() -> str:
    return json.dumps({"MessageType": MessageType.ECHO})


# ── response decoding ─────────────────────────────────────────────────────────


def decode(raw: str | bytes) -> dict[str, Any] | None:
    """Parse a frame, returning ``None`` for anything that is not a JSON object."""
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def message_type(message: dict[str, Any]) -> str:
    return str(message.get("MessageType", ""))


def identifier(message: dict[str, Any]) -> str:
    return str(message.get("InstrumentIdentifier", "") or "").strip()


def instruments_of(message: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract the instrument list, which the server keys inconsistently."""
    result = message.get("Result")
    if result is None:
        result = message.get("Instruments", [])
    return list(result) if isinstance(result, list) else []


def as_float(message: dict[str, Any], *keys: str, default: float = 0.0) -> float:
    """First key that carries a usable number, else ``default``.

    GDFL sends absent numerics as ``0``, ``""``, or ``null`` interchangeably;
    each of those collapses to the default rather than raising.
    """
    for key in keys:
        value = message.get(key)
        if value in (None, ""):
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return default


def as_int(message: dict[str, Any], *keys: str, default: int = 0) -> int:
    """Integer counterpart of :func:`as_float`; truncates floats from the wire."""
    for key in keys:
        value = message.get(key)
        if value in (None, ""):
            continue
        try:
            return int(float(value))
        except (TypeError, ValueError):
            continue
    return default


def epoch_to_ist(epoch_seconds: float, *, now: datetime | None = None) -> datetime:
    """Convert a GDFL epoch timestamp to naive IST wall-clock time.

    Storage is naive IST because that is what the existing ClickHouse tables and
    every downstream query expect. A missing or unparseable timestamp falls back
    to the current IST time so a record is never dropped over a clock quirk.
    """
    if epoch_seconds:
        try:
            return (
                datetime.fromtimestamp(float(epoch_seconds), tz=UTC)
                .astimezone(IST)
                .replace(tzinfo=None)
            )
        except (OverflowError, OSError, ValueError, TypeError):
            pass
    return (now or datetime.now(tz=IST)).replace(tzinfo=None)


def timestamp_of(message: dict[str, Any]) -> datetime:
    """Event time of a market message, preferring the exchange's trade time."""
    return epoch_to_ist(as_float(message, "LastTradeTime", "ServerTime"))
