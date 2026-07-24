"""Command-line interface.

nubra-capture                      # capture today (1s), until 15:32 IST
nubra-capture --strikes 25 --expiries 2 --poll 60
nubra-capture --interval 1m        # 1m keeps greeks/IV
nubra-capture --dry-run            # print the universe, fetch nothing
nubra-capture --preflight          # auth + one probe fetch, then exit
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

from . import __version__
from .config import Credentials, build_config, load_dotenv
from .errors import NubraError
from .logging_setup import configure_logging

log = logging.getLogger("nubra_capture")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nubra-capture",
        description="Poll-capture today's NIFTY futures and options from Nubra into Parquet.",
    )
    parser.add_argument("--version", action="version", version=f"nubra-capture {__version__}")

    parser.add_argument("--underlying", default="NIFTY", help="underlying index (default: NIFTY)")
    parser.add_argument("--exchange", default="NSE", help="exchange (default: NSE)")
    parser.add_argument(
        "--strikes",
        type=int,
        default=15,
        help="strikes either side of ATM (default 15 → 31 strikes)",
    )
    parser.add_argument(
        "--expiries", type=int, default=1, help="nearest option expiries to capture (default 1)"
    )
    parser.add_argument(
        "--fut-months", type=int, default=3, help="monthly futures to capture (default 3)"
    )
    parser.add_argument(
        "--interval",
        default="1s",
        choices=["1s", "1m"],
        help="bar interval; 1m also carries greeks/IV (default 1s)",
    )
    parser.add_argument(
        "--login-mode",
        default="otp",
        choices=["otp", "totp"],
        help="otp = prompt once; totp = auto from TOTP_SECRET (default otp)",
    )
    parser.add_argument(
        "--poll", type=int, default=60, help="seconds between refresh cycles (default 60)"
    )
    parser.add_argument("--until", default="15:32", help="stop time, IST HH:MM (default 15:32)")
    parser.add_argument("--out", default=".", help="output directory (default: alongside this run)")
    parser.add_argument(
        "--cred-dir",
        default=None,
        help="folder for .env and the SDK token cache (default: current dir)",
    )
    parser.add_argument(
        "--env-file",
        default=".env",
        help="dotenv file to load first (default: .env; ignored if absent)",
    )
    parser.add_argument("--csv", action="store_true", help="also write a .csv beside the parquet")
    parser.add_argument(
        "--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"]
    )
    parser.add_argument("--log-format", default="text", choices=["text", "json"])

    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="print the universe and exit")
    mode.add_argument(
        "--preflight", action="store_true", help="auth + discovery + one probe fetch, then exit"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging(level=args.log_level, fmt=args.log_format)

    try:
        load_dotenv(args.env_file)
        config = build_config(
            underlying=args.underlying,
            exchange=args.exchange,
            strikes=args.strikes,
            expiries=args.expiries,
            fut_months=args.fut_months,
            interval=args.interval,
            login_mode=args.login_mode,
            poll_seconds=args.poll,
            until=args.until,
            out_dir=args.out,
            cred_dir=args.cred_dir,
            write_csv=args.csv,
            script_dir=Path.cwd(),
        )
        credentials = Credentials.from_env(require_totp=config.requires_totp)

        log.info("nubra-capture %s\n%s", __version__, config.describe())
        config.out_dir.mkdir(parents=True, exist_ok=True)

        # Imported here so --dry-run/--help work even without pandas/SDK present.
        from .capture import CaptureSession

        session = CaptureSession(config, credentials)
        if args.dry_run:
            return session.dry_run()
        if args.preflight:
            return session.preflight()
        return session.run()

    except NubraError as exc:
        log.error("%s", exc)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
