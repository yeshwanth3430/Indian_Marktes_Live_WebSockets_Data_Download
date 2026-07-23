#!/usr/bin/env bash
#
# Start the SENSEX feed.
#
#   ./run.sh                 stream until stopped
#   ./run.sh check           validate config, ClickHouse and disk
#   ./run.sh init-schema     create the ClickHouse tables
#
# Everything runs from the repository root so relative paths in the config
# (data directory, schema directory) resolve the same way every time.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
CONFIG="$HERE/config.yaml"
COMMAND="${1:-run}"

cd "$ROOT"

if [[ -x .venv/bin/gdfl-feed ]]; then
    FEED=(.venv/bin/gdfl-feed)
elif command -v gdfl-feed >/dev/null 2>&1; then
    FEED=(gdfl-feed)
else
    echo "gdfl-feed is not installed. Run 'make install' in $ROOT first." >&2
    exit 1
fi

if [[ ! -f .env ]]; then
    echo "warning: no .env found in $ROOT — credentials must come from the environment" >&2
fi

exec "${FEED[@]}" "$COMMAND" --config "$CONFIG" "${@:2}"
