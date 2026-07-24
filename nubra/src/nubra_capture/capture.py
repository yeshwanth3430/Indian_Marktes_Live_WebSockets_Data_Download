"""The capture loop: discover, poll, rewrite the day's Parquet.

Each cycle refetches the whole session so far and rewrites the file atomically,
which is what makes the loop idempotent — a crash or restart loses nothing
because the next cycle refills the full day. The ATM is re-resolved periodically
so strikes are *added* if the market moves; existing contracts are never dropped,
so the output only ever grows within a day.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import logging
import signal
import time
from pathlib import Path
from typing import Any

import pandas as pd

from .config import CaptureConfig, Credentials
from .fetch import Fetcher
from .frames import isoformat_expiries, write_atomic
from .market import is_past, now_ist, seconds_until_open
from .universe import Universe, discover

log = logging.getLogger(__name__)


class CaptureSession:
    """Owns one capture run from login to the final flush."""

    def __init__(self, config: CaptureConfig, credentials: Credentials) -> None:
        self._config = config
        self._credentials = credentials
        self._stop = False
        self._client: Any = None
        self._fetcher: Fetcher | None = None
        self._universe: Universe | None = None

    # ── signal handling ───────────────────────────────────────────────────────

    def request_stop(self, *_: object) -> None:
        if not self._stop:
            log.info("stop requested — will flush after the current cycle")
            self._stop = True

    def _install_signal_handlers(self) -> None:
        for name in ("SIGINT", "SIGTERM"):
            sig = getattr(signal, name, None)
            if sig is not None:
                # ValueError/OSError if we are not on the main thread — harmless.
                with contextlib.suppress(ValueError, OSError):  # pragma: no cover
                    signal.signal(sig, self.request_stop)

    # ── setup ─────────────────────────────────────────────────────────────────

    def _authenticate(self) -> None:
        from .auth import login  # lazy: keeps the SDK import off the hot path

        self._client = login(
            self._credentials, self._config.cred_dir, totp_login=self._config.requires_totp
        )
        self._fetcher = Fetcher(self._client, self._config)

    def _discover(self) -> Universe:
        universe = discover(
            self._client,
            underlying=self._config.underlying,
            n_strikes=self._config.strikes,
            n_expiries=self._config.expiries,
            n_fut_months=self._config.fut_months,
            today=now_ist().date(),
        )
        self._universe = universe
        calls = -(-len(universe.contracts) // self._config.max_instruments_per_request)
        log.info(
            "universe ready",
            extra={
                "spot": universe.spot,
                "atm": universe.atm,
                "step": universe.step,
                "contracts": len(universe.contracts),
                "api_calls_per_cycle": calls,
                "expiries": isoformat_expiries(universe.contracts),
            },
        )
        return universe

    # ── modes ─────────────────────────────────────────────────────────────────

    def dry_run(self) -> int:
        """Resolve the universe and print it without fetching anything."""
        self._authenticate()
        universe = self._discover()
        preview = universe.contracts[:10]
        for contract in preview:
            log.info("  %s", contract["symbol"])
        log.info("… %d contracts total", len(universe.contracts))
        return 0

    def preflight(self) -> int:
        """Auth + discovery + one probe fetch, then exit. For a cron pre-check."""
        self._authenticate()
        universe = self._discover()
        day = now_ist().date()
        assert self._fetcher is not None
        self._fetcher.probe_intraday(universe.contracts, day)

        sample = next(
            (c for c in universe.contracts if c["instrument_type"] == "FUT"),
            universe.contracts[0],
        )
        frame, failures = self._fetcher.fetch_all([sample], day)
        if frame is None or frame.empty:
            raise RuntimeError(f"preflight fetch returned no rows ({failures} failed batches)")
        last_bar = pd.to_datetime(frame["datetime_IST"]).max()
        log.info(
            "preflight ok",
            extra={
                "rows": len(frame),
                "contracts": frame["symbol"].nunique(),
                "last_bar": last_bar,
            },
        )
        return 0

    def run(self) -> int:
        """The full capture: wait for open, probe, then poll until the stop time."""
        self._install_signal_handlers()
        self._authenticate()
        universe = self._discover()

        day = now_ist().date()
        self._wait_for_open(day)

        assert self._fetcher is not None
        self._fetcher.probe_intraday(universe.contracts, day)

        out_path = self._config.out_dir / f"{day.isoformat()}.parquet"
        self._poll_until_stop(day, out_path)
        return self._summarise(out_path)

    # ── loop ──────────────────────────────────────────────────────────────────

    def _wait_for_open(self, day: dt.date) -> None:
        wait = seconds_until_open(day)
        if wait <= 0:
            return
        log.info(
            "market not open yet — waiting %d:%02d:%02d until 09:15 IST",
            wait // 3600,
            (wait % 3600) // 60,
            wait % 60,
        )
        # Sleep in short slices so a stop signal is honoured promptly.
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline and not self._stop:
            time.sleep(min(5.0, deadline - time.monotonic()))

    def _poll_until_stop(self, day: dt.date, out_path: Path) -> None:
        assert self._fetcher is not None and self._universe is not None
        cycle = 0
        last_refresh = time.monotonic()

        while not self._stop:
            if is_past(self._config.stop_time):
                log.info("reached %s IST — stopping", self._config.stop_time.strftime("%H:%M"))
                break

            cycle += 1
            started = time.monotonic()
            frame, failures = self._fetcher.fetch_all(self._universe.contracts, day)

            if frame is None or frame.empty:
                log.info("cycle %d: no rows yet (%d failed batches)", cycle, failures)
            else:
                write_atomic(frame, out_path, write_csv=self._config.write_csv)
                last_bar = pd.to_datetime(frame["datetime_IST"]).max()
                log.info(
                    "cycle %d written",
                    extra={
                        "contracts": frame["symbol"].nunique(),
                        "rows": len(frame),
                        "last_bar": last_bar,
                        "elapsed_s": round(time.monotonic() - started, 1),
                        "failed_batches": failures,
                    },
                )

            if time.monotonic() - last_refresh > self._config.universe_refresh_seconds:
                last_refresh = time.monotonic()
                self._refresh_universe()

            self._sleep_remaining(started)

    def _refresh_universe(self) -> None:
        """Re-resolve the ATM and add any new near-the-money contracts."""
        assert self._universe is not None
        try:
            fresh = discover(
                self._client,
                underlying=self._config.underlying,
                n_strikes=self._config.strikes,
                n_expiries=self._config.expiries,
                n_fut_months=self._config.fut_months,
                today=now_ist().date(),
            )
        except Exception as exc:
            log.warning("universe refresh failed: %s", str(exc)[:80])
            return

        known = self._universe.symbols
        added = [c for c in fresh.contracts if c["symbol"] not in known]
        if added:
            self._universe.contracts.extend(added)
            log.info(
                "universe grew: ATM %s, added %d contracts (now %d)",
                fresh.atm,
                len(added),
                len(self._universe.contracts),
            )

    def _sleep_remaining(self, started: float) -> None:
        elapsed = time.monotonic() - started
        remaining = self._config.poll_seconds - elapsed
        deadline = time.monotonic() + remaining
        while time.monotonic() < deadline and not self._stop:
            time.sleep(min(1.0, deadline - time.monotonic()))

    # ── finish ────────────────────────────────────────────────────────────────

    def _summarise(self, out_path: Path) -> int:
        assert self._fetcher is not None and self._universe is not None
        if self._stop:
            log.info("interrupted — doing one final fetch")
            frame, _ = self._fetcher.fetch_all(self._universe.contracts, now_ist().date())
            if frame is not None and not frame.empty:
                write_atomic(frame, out_path, write_csv=self._config.write_csv)

        if not out_path.exists():
            log.warning("nothing saved")
            return 1

        final = pd.read_parquet(out_path)
        log.info(
            "saved %s",
            out_path,
            extra={
                "rows": len(final),
                "contracts": final["symbol"].nunique(),
                "first": str(final["datetime_IST"].min()),
                "last": str(final["datetime_IST"].max()),
                "columns": len(final.columns),
            },
        )
        return 0
