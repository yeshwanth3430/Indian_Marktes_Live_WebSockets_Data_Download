"""GDFL WebSocket transport.

:class:`GdflClient` owns the socket and everything that must survive a
disconnect: it re-authenticates, replays every subscription, and hands the
pipeline an uninterrupted stream of market messages. Three details are handled
here so no caller has to think about them:

* **Echo heartbeats** are answered inline and never surface to the caller.
* **Out-of-band messages** that arrive while awaiting a request/response reply
  (ticks racing an ``InstrumentsResult``) are buffered, not dropped.
* **Reconnects** back off exponentially, but a rejected API key fails fast
  instead of hammering the server.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import ssl
from collections import deque
from collections.abc import AsyncIterator, Iterable, Sequence
from typing import Any

import websockets
from websockets.exceptions import ConnectionClosed, InvalidStatus

from . import protocol
from .config import FeedConfig
from .errors import AuthenticationError, FeedError
from .models import InstrumentRef

log = logging.getLogger(__name__)


def _resolve_connect() -> Any:
    """Find the connect implementation for the installed websockets release."""
    try:  # websockets >= 13 exposes the modern implementation here.
        from websockets.asyncio.client import connect
    except ImportError:  # pragma: no cover - older websockets releases
        return websockets.connect
    return connect


ws_connect: Any = _resolve_connect()


class SubscriptionMode:
    """Which stream an instrument is subscribed to."""

    REALTIME = "realtime"
    SNAPSHOT = "snapshot"


class GdflClient:
    """An authenticated, self-healing GDFL session."""

    def __init__(self, config: FeedConfig, api_key: str) -> None:
        self._config = config
        self._api_key = api_key
        self._ws: Any = None
        # Ordered so subscriptions are replayed exactly as first requested.
        self._subscriptions: dict[InstrumentRef, set[str]] = {}
        self._pending: deque[dict[str, Any]] = deque()
        self._connected_at_least_once = False

    # ── connection lifecycle ──────────────────────────────────────────────────

    @property
    def is_connected(self) -> bool:
        return self._ws is not None

    def _ssl_context(self) -> ssl.SSLContext | None:
        if not self._config.is_tls:
            return None
        if self._config.verify_tls:
            return ssl.create_default_context()
        log.warning("TLS certificate verification is disabled (feed.verify_tls=false)")
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return context

    async def connect(self) -> None:
        """Open the socket and authenticate, raising on failure."""
        separator = "&" if "?" in self._config.url else "?"
        uri = f"{self._config.url}{separator}api_key={self._api_key}"

        log.info("connecting to feed", extra={"endpoint": self._redact(uri)})
        try:
            self._ws = await ws_connect(
                uri,
                # GDFL heartbeats at the application level via Echo; a second
                # protocol-level ping would only add noise.
                ping_interval=None,
                max_size=self._config.max_message_bytes,
                open_timeout=self._config.open_timeout,
                ssl=self._ssl_context(),
            )
        except (TimeoutError, OSError, InvalidStatus) as exc:
            raise FeedError(
                f"could not connect to {self._redact(self._config.url)}: {exc}"
            ) from exc

        self._pending.clear()
        await self._authenticate()
        self._connected_at_least_once = True
        log.info("feed session established")

    async def close(self) -> None:
        """Close the socket, ignoring errors from an already-dead connection."""
        if self._ws is not None:
            with contextlib.suppress(Exception):
                await self._ws.close()
            self._ws = None

    async def __aenter__(self) -> GdflClient:
        await self.connect()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    def _redact(self, uri: str) -> str:
        """Strip the API key so a URL is safe to log."""
        return uri.replace(self._api_key, "***") if self._api_key else uri

    # ── framing ───────────────────────────────────────────────────────────────

    async def _send(self, payload: str) -> None:
        if self._ws is None:
            raise FeedError("not connected")
        await self._ws.send(payload)

    async def _next_message(self, timeout: float) -> dict[str, Any] | None:
        """Next decoded message, or ``None`` on timeout / undecodable frame.

        Echo heartbeats are answered here and reported as ``None`` so they never
        reach business logic.
        """
        if self._ws is None:
            raise FeedError("not connected")

        try:
            raw = await asyncio.wait_for(self._ws.recv(), timeout=timeout)
        except TimeoutError:
            return None

        message = protocol.decode(raw)
        if message is None:
            return None

        if protocol.message_type(message) == protocol.MessageType.ECHO:
            with contextlib.suppress(Exception):
                await self._send(protocol.echo_reply())
            return None

        return message

    async def _await_reply(
        self, wanted: str | frozenset[str], timeout: float
    ) -> dict[str, Any] | None:
        """Wait for a specific message type, buffering anything else.

        Market data that arrives mid-handshake is queued for :meth:`stream`
        rather than discarded — during pre-open every tick counts.
        """
        expected = {wanted} if isinstance(wanted, str) else set(wanted)
        deadline = asyncio.get_running_loop().time() + timeout

        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return None

            message = await self._next_message(min(self._config.recv_timeout, remaining))
            if message is None:
                continue
            if protocol.message_type(message) in expected:
                return message
            self._pending.append(message)

    async def _authenticate(self) -> None:
        await self._send(protocol.authenticate_request(self._api_key))
        reply = await self._await_reply(
            protocol.MessageType.AUTHENTICATE_RESULT, self._config.request_timeout
        )
        if reply is None:
            raise AuthenticationError("no AuthenticateResult received before timeout")
        if reply.get("Complete") is not True:
            raise AuthenticationError(f"feed rejected the API key: {reply.get('Message') or reply}")
        log.info("authenticated")

    # ── requests ──────────────────────────────────────────────────────────────

    async def fetch_instruments(self, exchange: str, product: str) -> list[dict[str, Any]]:
        """Download the instrument master for one exchange/product pair."""
        await self._send(protocol.instruments_request(exchange, product))
        reply = await self._await_reply(
            protocol.MessageType.INSTRUMENTS_RESULT, self._config.request_timeout
        )
        if reply is None:
            log.warning("no InstrumentsResult for %s/%s within timeout", exchange, product)
            return []

        instruments = protocol.instruments_of(reply)
        log.info(
            "instrument master loaded",
            extra={"exchange": exchange, "product": product, "count": len(instruments)},
        )
        return instruments

    # ── subscriptions ─────────────────────────────────────────────────────────

    async def subscribe(
        self, instrument: InstrumentRef, *, realtime: bool = True, snapshot: bool = True
    ) -> None:
        """Subscribe one instrument and remember it for replay after a reconnect."""
        modes = self._subscriptions.setdefault(instrument, set())
        if realtime:
            await self._send(protocol.realtime_request(instrument.exchange, instrument.symbol))
            modes.add(SubscriptionMode.REALTIME)
        if snapshot:
            await self._send(protocol.snapshot_request(instrument.exchange, instrument.symbol))
            modes.add(SubscriptionMode.SNAPSHOT)

    async def subscribe_many(
        self, instruments: Sequence[InstrumentRef], *, realtime: bool = True, snapshot: bool = True
    ) -> None:
        """Subscribe a batch, pacing requests so the server does not throttle us."""
        for instrument in instruments:
            await self.subscribe(instrument, realtime=realtime, snapshot=snapshot)
            if self._config.subscribe_interval:
                await asyncio.sleep(self._config.subscribe_interval)

    async def unsubscribe(self, instrument: InstrumentRef) -> None:
        """Drop an instrument from both streams and from the replay set."""
        modes = self._subscriptions.pop(instrument, set())
        if SubscriptionMode.REALTIME in modes:
            await self._send(
                protocol.realtime_request(instrument.exchange, instrument.symbol, unsubscribe=True)
            )
        if SubscriptionMode.SNAPSHOT in modes:
            await self._send(
                protocol.snapshot_request(instrument.exchange, instrument.symbol, unsubscribe=True)
            )

    async def _replay_subscriptions(self) -> None:
        if not self._subscriptions:
            return
        log.info("replaying %d subscriptions", len(self._subscriptions))
        for instrument, modes in list(self._subscriptions.items()):
            if SubscriptionMode.REALTIME in modes:
                await self._send(protocol.realtime_request(instrument.exchange, instrument.symbol))
            if SubscriptionMode.SNAPSHOT in modes:
                await self._send(protocol.snapshot_request(instrument.exchange, instrument.symbol))
            if self._config.subscribe_interval:
                await asyncio.sleep(self._config.subscribe_interval)
        log.info("subscriptions replayed")

    # ── probing ───────────────────────────────────────────────────────────────

    async def wait_for_tick(
        self, instruments: Iterable[InstrumentRef], timeout: float
    ) -> dict[str, Any] | None:
        """Wait for the first realtime tick from any of ``instruments``.

        Used to discover the live spot level, which anchors the option chain.
        """
        wanted = {ref.symbol.upper() for ref in instruments}
        deadline = asyncio.get_running_loop().time() + timeout

        while asyncio.get_running_loop().time() < deadline:
            remaining = deadline - asyncio.get_running_loop().time()
            message = await self._next_message(min(self._config.recv_timeout, remaining))
            if message is None:
                continue

            if (
                protocol.message_type(message) == protocol.MessageType.REALTIME_RESULT
                and protocol.identifier(message).upper() in wanted
            ):
                return message

            self._pending.append(message)

        return None

    # ── streaming ─────────────────────────────────────────────────────────────

    async def stream(self, stop: asyncio.Event) -> AsyncIterator[dict[str, Any]]:
        """Yield market messages until ``stop`` is set, reconnecting as needed.

        Raises:
            AuthenticationError: if the server rejects our key on reconnect;
                retrying that would never succeed.
        """
        if not self._connected_at_least_once:
            raise FeedError("stream() called before connect()")

        attempt = 0
        while not stop.is_set():
            # Anything buffered during the handshake is real market data.
            while self._pending and not stop.is_set():
                yield self._pending.popleft()

            try:
                message = await self._next_message(self._config.recv_timeout)
                attempt = 0
                if message is not None:
                    yield message
                continue
            except ConnectionClosed as exc:
                log.warning("feed disconnected: %s", exc)
            except FeedError:
                raise
            except OSError as exc:
                log.warning("feed transport error: %s", exc)

            if stop.is_set():
                break

            attempt += 1
            delay = self._config.reconnect.delay_for(attempt)
            log.info("reconnecting in %.1fs (attempt %d)", delay, attempt)

            # Interruptible sleep: shutdown should not wait out the backoff.
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=delay)
            if stop.is_set():
                break

            await self.close()
            try:
                await self.connect()
                await self._replay_subscriptions()
            except AuthenticationError:
                raise
            except (FeedError, ConnectionClosed, OSError) as exc:
                log.warning("reconnect attempt %d failed: %s", attempt, exc)
