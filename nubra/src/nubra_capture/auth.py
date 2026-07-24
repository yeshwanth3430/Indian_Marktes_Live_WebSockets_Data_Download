"""Nubra SDK initialisation and login.

The SDK reads credentials from the environment and writes its own token cache
(``auth_data.db``) into the *current working directory*. Two consequences are
handled here:

* We ``chdir`` into the configured credential directory only for the login call,
  so the cache lands in a known, git-ignored place and the process's working
  directory is otherwise left untouched.
* In ``totp`` mode the SDK prompts for a code on stdin; we patch :func:`input`
  for the duration of login to answer it from ``TOTP_SECRET``, then restore it.

The SDK is imported lazily so the rest of the package (and its tests) load
without it installed.
"""

from __future__ import annotations

import builtins
import contextlib
import logging
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .config import Credentials
from .errors import AuthError

log = logging.getLogger(__name__)


def _current_totp(secret: str) -> str:
    import pyotp

    return str(pyotp.TOTP(secret).now())


@contextlib.contextmanager
def _auto_totp(secret: str | None) -> Iterator[None]:
    """Answer the SDK's interactive 'Enter TOTP' prompt from ``secret``."""
    if not secret:
        yield
        return

    original = builtins.input

    def patched(prompt: object = "") -> str:
        if "Enter TOTP" in str(prompt):
            log.info("supplying TOTP from TOTP_SECRET")
            return _current_totp(secret)
        return original(str(prompt))

    builtins.input = patched
    try:
        yield
    finally:
        builtins.input = original


@contextlib.contextmanager
def _in_directory(path: Path) -> Iterator[None]:
    previous = Path.cwd()
    path.mkdir(parents=True, exist_ok=True)
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


def login(credentials: Credentials, cred_dir: Path, *, totp_login: bool) -> Any:
    """Initialise the SDK and return a ``MarketData`` client.

    Raises:
        AuthError: if the SDK cannot be imported or login fails.
    """
    try:
        from nubra_python_sdk.marketdata.market_data import MarketData
        from nubra_python_sdk.start_sdk import InitNubraSdk, NubraEnv
    except ImportError as exc:  # pragma: no cover - depends on optional SDK
        raise AuthError(
            "nubra-python-sdk is not installed. Install it with "
            "`pip install nubra-python-sdk` (or the project's [live] extra)."
        ) from exc

    log.info("authenticating with Nubra", extra={"creds": credentials.redacted()})
    try:
        with _in_directory(cred_dir), _auto_totp(credentials.totp_secret if totp_login else None):
            sdk = InitNubraSdk(NubraEnv.PROD, env_creds=True, totp_login=totp_login)
            client = MarketData(sdk)
    except AuthError:
        raise
    except Exception as exc:  # pragma: no cover - SDK failure surface
        raise AuthError(f"Nubra login failed: {exc}") from exc

    log.info("authenticated; token cache in %s", cred_dir)
    return client
