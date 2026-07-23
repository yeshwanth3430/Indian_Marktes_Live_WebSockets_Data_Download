"""Command-line interface.

Each index has a deployment folder holding its ``config.yaml``::

    gdfl-feed run         --config "GDFL-NIFTY-WebSockets-1sec and 1min/config.yaml"
    gdfl-feed init-schema --config "<folder>/config.yaml"   # create the tables
    gdfl-feed check       --config "<folder>/config.yaml"   # validate config + links
    gdfl-feed show-config --config "<folder>/config.yaml"   # print resolved settings

Those folders also provide a ``run.sh`` wrapper that fills in the path.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
import sys
from pathlib import Path

from . import __version__
from .config import AppConfig, load_config
from .errors import GdflError
from .logging_setup import configure_logging
from .pipeline import FeedRunner

log = logging.getLogger("gdfl_feed")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gdfl-feed",
        description="Stream Global Datafeeds index and option data into ClickHouse.",
    )
    parser.add_argument("--version", action="version", version=f"gdfl-feed {__version__}")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "-c", "--config", required=True, type=Path, help="path to a profile YAML file"
    )
    common.add_argument(
        "--env-file",
        type=Path,
        default=Path(".env"),
        help="dotenv file to load before reading config (default: .env; ignored if absent)",
    )
    common.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="override runtime.log_level from the config file",
    )
    common.add_argument(
        "--log-format", choices=["text", "json"], help="override runtime.log_format"
    )

    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("run", parents=[common], help="stream the feed until stopped")

    schema_parser = subparsers.add_parser(
        "init-schema", parents=[common], help="create the ClickHouse tables"
    )
    schema_parser.add_argument("--schema-dir", type=Path, help="directory holding the .sql files")
    schema_parser.add_argument(
        "--dry-run", action="store_true", help="print the DDL instead of executing it"
    )

    subparsers.add_parser(
        "check", parents=[common], help="validate the config and probe ClickHouse"
    )
    subparsers.add_parser(
        "show-config", parents=[common], help="print resolved settings (no credentials)"
    )

    return parser


def _load(args: argparse.Namespace) -> AppConfig:
    config = load_config(args.config, env_file=args.env_file)
    configure_logging(
        level=args.log_level or config.log_level,
        fmt=args.log_format or config.log_format,
    )
    return config


# ── commands ──────────────────────────────────────────────────────────────────


def cmd_run(args: argparse.Namespace) -> int:
    config = _load(args)
    log.info("gdfl-feed %s starting\n%s", __version__, config.describe())
    return asyncio.run(_run_until_signalled(config))


async def _run_until_signalled(config: AppConfig) -> int:
    runner = FeedRunner(config)
    loop = asyncio.get_running_loop()

    for signame in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, signame, None)
        if sig is None:
            continue
        # Signal handlers must not raise inside the loop: flag the runner and
        # let it unwind through its own shutdown path so buffers are flushed.
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, runner.request_stop)

    return await runner.run()


def cmd_init_schema(args: argparse.Namespace) -> int:
    from .schema import apply_schema

    config = _load(args)
    apply_schema(config.clickhouse, args.schema_dir, dry_run=args.dry_run)
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    from .schema import render_statements
    from .sinks import open_client

    config = _load(args)
    print(config.describe())
    print()

    ok = True

    render_statements(config.clickhouse)
    print("[ ok ] configuration and DDL templates are valid")

    if config.clickhouse.enabled:
        try:
            client = open_client(config.clickhouse)
            missing = [
                table
                for table in config.clickhouse.tables.values()
                if not client.command(f"EXISTS TABLE {_quoted(table)}")
            ]
            client.close()
            print(
                f"[ ok ] clickhouse reachable at {config.clickhouse.host}:{config.clickhouse.port}"
            )
            if missing:
                ok = False
                print(f"[fail] missing tables: {', '.join(missing)} — run `gdfl-feed init-schema`")
            else:
                print("[ ok ] every configured table exists")
        except GdflError as exc:
            ok = False
            print(f"[fail] {exc}")

    if config.csv.enabled:
        try:
            config.csv.directory.mkdir(parents=True, exist_ok=True)
            probe = config.csv.directory / ".write-probe"
            probe.write_text("", encoding="utf-8")
            probe.unlink()
            print(f"[ ok ] csv directory writable: {config.csv.directory}")
        except OSError as exc:
            ok = False
            print(f"[fail] csv directory not writable: {exc}")

    return 0 if ok else 1


def _quoted(table: str) -> str:
    from .config import quote_identifier

    return quote_identifier(table)


def cmd_show_config(args: argparse.Namespace) -> int:
    config = _load(args)
    print(config.describe())
    return 0


COMMANDS = {
    "run": cmd_run,
    "init-schema": cmd_init_schema,
    "check": cmd_check,
    "show-config": cmd_show_config,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return COMMANDS[args.command](args)
    except GdflError as exc:
        # Configuration and feed errors are expected failure modes: report them
        # as a clear message, not a traceback.
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
