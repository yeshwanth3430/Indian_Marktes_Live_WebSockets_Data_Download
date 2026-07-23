# GDFL WebSocket feeds

Real-time ingestion of [Global Datafeeds](https://globaldatafeeds.in/) (GDFL) Indian index
and option-chain data into ClickHouse, with an append-only CSV backup.

Two complete, independent projects — each one runs, tests, builds and deploys on its own,
and can be pushed to its own repository as-is:

| Project | Index | Options | Strike window |
| --- | --- | --- | --- |
| [`GDFL-NIFTY-WebSockets-1sec and 1min/`](GDFL-NIFTY-WebSockets-1sec%20and%201min/) | NIFTY 50 (`NSE_IDX`) | `NFO` | ±700 pts, 50-pt grid |
| [`GDFL-sensex-WebSockets-1sec and 1min/`](GDFL-sensex-WebSockets-1sec%20and%201min/) | SENSEX (`BSE_IDX`) | `BFO` | ±1500 pts, 100-pt grid |

Both record the same four datasets off a single WebSocket session:

| Resolution | GDFL subscription | Datasets |
| --- | --- | --- |
| ~1-second ticks | `SubscribeRealtime` | `spot_tick`, `option_tick` — LTP, bid/ask, OI, VWAP |
| 1-minute bars | `SubscribeSnapshot` | `spot_bar`, `option_bar` — OHLC(V) |

## Getting started

Pick a project and work inside it. Each has its own README with the full details.

```bash
cd "GDFL-NIFTY-WebSockets-1sec and 1min"

make install                 # venv + package + dev tooling
cp .env.example .env         # then fill in GDFL_API_KEY and GDFL_WS_URL

./run.sh init-schema         # create the ClickHouse tables
./run.sh check               # validate config, database and disk
./run.sh                     # stream until Ctrl-C
```

The two projects are independent, so they can run side by side on one host, against
different ClickHouse servers, on different schedules.

## What each project contains

```
config.yaml            instruments, strike window, tables, batching
.env.example           credential template (never commit the real .env)
run.sh                 wrapper: run / check / init-schema
schema/                DDL templates — source of truth for table structure
schema.sql             the same DDL with this project's table names substituted
src/gdfl_feed/         the engine: config, protocol, client, sinks, pipeline, cli
tests/                 146 tests; no live feed or database required
Dockerfile             non-root image, IST timezone, JSON logs
docker-compose.yml     feed + ClickHouse
*.service              systemd unit with graceful SIGINT shutdown
Makefile               install, lint, test, schema, run
legacy/                the original script, for reference only
```

## Credentials

`GDFL_API_KEY` and `CLICKHOUSE_PASSWORD` are read **only** from the environment. The config
loader never reads them from YAML, so no configuration file can leak one, and the API key is
stripped from logged URLs. `.gitignore` covers `.env`, `data/`, `*.csv` and `legacy/`.

If a key was ever committed anywhere, rotate it — history is public once pushed.

## Pushing one project as its own repository

```bash
cd "GDFL-NIFTY-WebSockets-1sec and 1min"
git init -b main && git add -A && git commit -m "Initial commit"
gh repo create <name> --public --source=. --remote=origin --push
```

Each project already carries its own `.gitignore`, `LICENSE` and
`.github/workflows/ci.yml` (lint, types, tests on 3.11/3.12, a gitleaks history scan and a
Docker build), so nothing needs adjusting first.

## History

Each project keeps the standalone script it replaced in its own `legacy/` folder, for
reference only — nothing runs or imports it. Their credential constants are masked
placeholders, which is why they are safe to commit; do not paste real values back in.
Each `legacy/README.md` lists the behaviour differences that affect recorded data.

## License

MIT — see [LICENSE](LICENSE).

Not affiliated with Global Datafeeds. A GDFL subscription and its entitlements are required;
what you can subscribe to is set by your plan.
