#!/usr/bin/env bash
#
# Convenience wrapper around the gdfl-feed CLI for this project.
#
#   ./run.sh                 stream until stopped
#   ./run.sh check           validate config, ClickHouse and disk
#   ./run.sh init-schema     create the ClickHouse tables
#   ./run.sh run --log-level DEBUG
#
# Always runs from this directory so relative paths in config.yaml resolve
# the same way no matter where it is invoked from.

set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"

if [[ -x .venv/bin/gdfl-feed ]]; then
    FEED=(.venv/bin/gdfl-feed)
elif command -v gdfl-feed >/dev/null 2>&1; then
    FEED=(gdfl-feed)
else
    echo "gdfl-feed is not installed. Run 'make install' first." >&2
    exit 1
fi

if [[ ! -f .env ]]; then
    echo "warning: no .env here — credentials must come from the environment" >&2
fi

exec "${FEED[@]}" "${1:-run}" --config config.yaml "${@:2}"
