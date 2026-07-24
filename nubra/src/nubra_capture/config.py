"""Typed, validated capture settings.

Two sources, and the split matters for a public repository:

* **Credentials** (phone, MPIN, TOTP secret) are read *only* from the environment
  — never from a file this repo tracks — so no committed file can leak one.
* **Capture parameters** (strikes, expiries, interval, …) come from the CLI with
  sensible defaults.

Everything is validated and frozen up front, so a bad interval or an impossible
strike count fails immediately with a clear message rather than mid-session.
"""

from __future__ import annotations

import datetime as dt
import os
from dataclasses import dataclass
from pathlib import Path

from .errors import ConfigError

ENV_PHONE = "PHONE_NO"
ENV_MPIN = "MPIN"
ENV_TOTP_SECRET = "TOTP_SECRET"

VALID_INTERVALS = ("1s", "1m")
VALID_LOGIN_MODES = ("otp", "totp")


def load_dotenv(path: str | Path = ".env", *, override: bool = False) -> None:
    """Load ``KEY=value`` pairs from a dotenv file into the environment.

    A missing file is not an error; in production the environment is normally
    populated by the shell or a secrets manager. Existing variables win unless
    ``override`` is set.
    """
    dotenv = Path(path)
    if not dotenv.is_file():
        return
    for raw in dotenv.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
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


@dataclass(frozen=True, slots=True)
class Credentials:
    """Nubra login secrets, sourced from the environment only."""

    phone: str
    mpin: str
    totp_secret: str | None

    @classmethod
    def from_env(cls, *, require_totp: bool) -> Credentials:
        phone = os.getenv(ENV_PHONE, "").strip()
        mpin = os.getenv(ENV_MPIN, "").strip()
        totp = (os.getenv(ENV_TOTP_SECRET, "") or "").strip() or None

        missing = [name for name, val in ((ENV_PHONE, phone), (ENV_MPIN, mpin)) if not val]
        if missing:
            raise ConfigError(
                f"missing required credential(s): {', '.join(missing)}. "
                "Copy .env.example to .env and fill it in, or export them."
            )
        if require_totp and not totp:
            raise ConfigError(
                f"{ENV_TOTP_SECRET} must be set when login-mode is 'totp'; "
                "use login-mode 'otp' to enter the code interactively instead."
            )
        return cls(phone=phone, mpin=mpin, totp_secret=totp)

    def redacted(self) -> str:
        """A description safe to log: last two digits of the phone, nothing else."""
        tail = self.phone[-2:] if len(self.phone) >= 2 else "??"
        return f"phone=*******{tail} totp={'set' if self.totp_secret else 'interactive'}"


@dataclass(frozen=True, slots=True)
class CaptureConfig:
    """A fully validated capture run."""

    underlying: str
    exchange: str
    strikes: int
    expiries: int
    fut_months: int
    interval: str
    login_mode: str
    poll_seconds: int
    stop_time: dt.time
    out_dir: Path
    cred_dir: Path
    write_csv: bool

    # Rate budget — Nubra caps ~60 calls/min; stay comfortably under.
    max_instruments_per_request: int = 5
    max_calls_per_min: int = 45
    api_call_delay: float = 0.5
    max_retries: int = 4
    retry_backoff: tuple[int, ...] = (30, 60, 90, 120)
    universe_refresh_seconds: int = 900

    @property
    def requires_totp(self) -> bool:
        return self.login_mode == "totp"

    def describe(self) -> str:
        return "\n".join(
            [
                f"underlying   : {self.underlying} ({self.exchange})",
                f"universe     : ATM ±{self.strikes} strikes, "
                f"{self.expiries} option expiry/expiries, {self.fut_months} future month(s)",
                f"interval     : {self.interval}   poll: {self.poll_seconds}s   "
                f"until: {self.stop_time:%H:%M} IST",
                f"login mode   : {self.login_mode}",
                f"output       : {self.out_dir}" + ("  (+csv)" if self.write_csv else ""),
            ]
        )


def parse_stop_time(text: str) -> dt.time:
    try:
        hh, mm = (int(part) for part in text.split(":", 1))
        return dt.time(hh, mm)
    except (ValueError, TypeError) as exc:
        raise ConfigError(f"--until must be HH:MM in IST, got {text!r}") from exc


def build_config(
    *,
    underlying: str,
    exchange: str,
    strikes: int,
    expiries: int,
    fut_months: int,
    interval: str,
    login_mode: str,
    poll_seconds: int,
    until: str,
    out_dir: str | Path,
    cred_dir: str | Path | None,
    write_csv: bool,
    script_dir: Path,
) -> CaptureConfig:
    """Validate raw CLI inputs into a frozen :class:`CaptureConfig`."""
    if interval not in VALID_INTERVALS:
        raise ConfigError(f"interval must be one of {VALID_INTERVALS}, got {interval!r}")
    if login_mode not in VALID_LOGIN_MODES:
        raise ConfigError(f"login-mode must be one of {VALID_LOGIN_MODES}, got {login_mode!r}")
    if strikes < 0:
        raise ConfigError(f"strikes must be >= 0, got {strikes}")
    if expiries < 1:
        raise ConfigError(f"expiries must be >= 1, got {expiries}")
    if fut_months < 0:
        raise ConfigError(f"fut-months must be >= 0, got {fut_months}")
    if poll_seconds < 1:
        raise ConfigError(f"poll must be >= 1, got {poll_seconds}")

    resolved_out = Path(out_dir)
    if not resolved_out.is_absolute():
        resolved_out = (script_dir / resolved_out).resolve()
    resolved_cred = Path(cred_dir).resolve() if cred_dir else script_dir

    return CaptureConfig(
        underlying=underlying.upper(),
        exchange=exchange.upper(),
        strikes=strikes,
        expiries=expiries,
        fut_months=fut_months,
        interval=interval,
        login_mode=login_mode,
        poll_seconds=poll_seconds,
        stop_time=parse_stop_time(until),
        out_dir=resolved_out,
        cred_dir=resolved_cred,
        write_csv=write_csv,
    )
