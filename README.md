# gdfl-feed

Real-time ingestion of [Global Datafeeds](https://globaldatafeeds.in/) (GDFL) Indian index
and option-chain data into ClickHouse, with an append-only CSV backup.

One WebSocket session carries two resolutions for the same instruments:

| Stream | GDFL subscription | Message | Dataset | Contents |
| --- | --- | --- | --- | --- |
| ~1-second ticks | `SubscribeRealtime` | `RealtimeResult` | `spot_tick`, `option_tick` | LTP, best bid/ask, OI, VWAP |
| 1-minute bars | `SubscribeSnapshot` | `RealtimeSnapshotResult` | `spot_bar`, `option_bar` | OHLC(V) |

The option chain is chosen at startup: the live spot level anchors a strike window, and
the contracts nearest the money within that window are subscribed.

---

## Layout

One tested engine, one deployment folder per index:

```
src/gdfl_feed/                          the ingestion engine (shared, tested)
schema/                                 DDL templates, one per dataset
tests/                                  136 tests, no live feed required

GDFL-NIFTY-WebSockets-1sec and 1min/    NIFTY  — config, run.sh, compose, systemd, DDL
GDFL-sensex-WebSockets-1sec and 1min/   SENSEX — the same, for SENSEX
```

A fix in the engine applies to every index. Adding a third index means adding a folder
with a `config.yaml` — no new Python.

## Quick start

```bash
git clone <your-fork-url> && cd gdfl-feed
make install                    # venv + package + dev tooling

cp .env.example .env            # then fill in GDFL_API_KEY and GDFL_WS_URL
$EDITOR .env

cd "GDFL-NIFTY-WebSockets-1sec and 1min"
./run.sh init-schema            # create the ClickHouse tables
./run.sh check                  # validate config, DB and disk
./run.sh                        # stream until Ctrl-C
```

SENSEX is the same three commands in `GDFL-sensex-WebSockets-1sec and 1min/`.
Each folder's README covers what it records and which settings to tune.

### From the repository root

```bash
make run CONFIG="GDFL-sensex-WebSockets-1sec and 1min/config.yaml"

# or the CLI directly
gdfl-feed run --config "GDFL-NIFTY-WebSockets-1sec and 1min/config.yaml"
```

## Commands

| Command | Purpose |
| --- | --- |
| `gdfl-feed run` | Stream until `SIGINT`/`SIGTERM`, flushing buffers on the way out |
| `gdfl-feed init-schema` | Create the configured tables (`--dry-run` prints the DDL) |
| `gdfl-feed check` | Validate config, probe ClickHouse, confirm tables and disk |
| `gdfl-feed show-config` | Print resolved settings, credentials excluded |

Useful flags: `--log-level DEBUG` to see every record, `--log-format json` for log shippers,
`--env-file` to point at a dotenv file other than `.env`.

## Configuration

Two layers, and the split is deliberate:

- **`<index folder>/config.yaml`** — deployment shape: instruments, strike window, table
  names, batching. Committed to the repository.
- **Environment** — everything secret or host-specific. Values are referenced from YAML as
  `${VAR}` or `${VAR:-default}` and resolved at load time.

**Credentials are never read from YAML.** `GDFL_API_KEY` and `CLICKHOUSE_PASSWORD` are read
straight from the environment, so no configuration file can leak one. See `.env.example`
for the full list; `.env` is git-ignored.

Configuration is validated up front — a bad table name, an unparseable expiry, or a missing
API key fails at startup with a specific message, not at 09:15 on the first tick.

### Selected settings

| Key | Meaning |
| --- | --- |
| `options.strike_radius` / `strike_step` | Strike window around spot, in index points |
| `options.expiry` | `nearest`, or a fixed ISO date such as `2026-05-07` |
| `options.max_symbols` | Subscription cap; contracts nearest the money win |
| `clickhouse.batch_rows` / `batch_seconds` | Insert sizing (see below) |
| `clickhouse.max_buffered_rows` | Memory ceiling while the database is unreachable |
| `csv.rotate_daily` | One file per dataset per day |
| `runtime.stats_interval_seconds` | Throughput logging cadence |

## Storage

### ClickHouse

The DDL in [`schema/`](schema/) is the source of truth for table structure. Each file carries
a placeholder filled from the profile's `clickhouse.tables` mapping, so one schema serves
every index, and a test asserts the DDL columns still match the columns the code writes.
All statements are `CREATE TABLE IF NOT EXISTS` — applying the schema to a populated
database is a no-op. Each deployment folder also ships a `schema.sql` with its own table
names already substituted, regenerated with `make render-schema`.

- Tick tables are `MergeTree`, partitioned monthly.
- Bar tables are `ReplacingMergeTree`: the feed re-sends the developing minute, so each
  minute collapses to one final bar. Add `FINAL` to a query when you need the deduplicated
  view before the background merge runs.
- `time_date` is **naive IST wall-clock time**, matching the existing tables and every
  downstream query. `ingested_at` is server-filled, so the gap between the two is the
  end-to-end ingestion lag.

Writes are batched. ClickHouse creates a part per insert, and a part per tick across a
hundred instruments exhausts the merge scheduler within minutes (`TOO_MANY_PARTS`); rows
accumulate until `batch_rows` or `batch_seconds` is reached, whichever comes first. The
driver is synchronous, so inserts run in a worker thread and never block the socket reader.

Pointing this at pre-existing tables is a matter of setting `clickhouse.tables` to their
names — hyphenated legacy names such as `gdfl-spot-sec` are valid and quoted correctly.

### CSV

Every record also lands in `data/<prefix>_<dataset>_<date>.csv`, opened for **append** and
flushed on a timer. This is the safety net: if ClickHouse is down, the session is still on
disk and can be backfilled. A market session cannot be replayed; a database can.

## Operations

Failure handling, in short:

| Failure | Behaviour |
| --- | --- |
| Feed disconnects | Reconnect with exponential backoff, re-authenticate, replay every subscription |
| API key rejected | Fail fast — retrying will never succeed |
| ClickHouse unreachable at startup | Log and continue CSV-only |
| Insert fails | Retry with backoff and a fresh client; after the last attempt, drop the batch and say so — the rows are in CSV |
| Buffer hits `max_buffered_rows` | Shed the oldest rows rather than exhaust memory |
| `SIGINT` / `SIGTERM` | Stop reading, flush both sinks, exit 0 |

Throughput, per-sink counters and dropped-row counts are logged every
`runtime.stats_interval_seconds` and again at shutdown.

### Docker and systemd

Each deployment folder carries its own `docker-compose.yml` and systemd unit:

```bash
cd "GDFL-NIFTY-WebSockets-1sec and 1min"
docker compose up -d          # feed + ClickHouse
docker compose logs -f nifty-feed
```

The image runs as a non-root user, sets `TZ=Asia/Kolkata` so daily rotation follows the
Indian trading day, and defaults to JSON logs. Mount `/data` to keep CSV backups. The
systemd units stop with `SIGINT` and allow 60s, so the sinks flush before exit.

## Development

```bash
make check    # ruff + mypy (strict) + pytest
make test
make format
```

The layers are separated so the parts worth testing are testable without a live feed:

```
config.py       load and validate YAML + environment
protocol.py     GDFL wire format: requests and field decoding
client.py       socket, authentication, subscriptions, reconnect
instruments.py  expiry and option-chain selection (pure functions)
normalize.py    GDFL messages → typed records
models.py       datasets, column order, records
sinks/          ClickHouse (batched) and CSV (rotating), behind one interface
pipeline.py     startup order, dispatch, shutdown, statistics
schema.py       render and apply the DDL
cli.py          argument parsing and commands
```

## Notes for anyone migrating from the original scripts

The two standalone scripts this replaces are preserved in `legacy/`, which is git-ignored
because such files often carry a live API key. Behaviour differences worth knowing:

- **Column names and order are unchanged**, so existing tables and queries keep working.
- Inserts are batched rather than one-per-tick.
- CSV files append instead of truncating, so a restart mid-session no longer erases the
  morning's data.
- When `max_symbols` binds, the contracts nearest the money are kept. Truncating a
  strike-sorted list — the original behaviour — kept only the deepest out-of-the-money
  calls and dropped everything liquid.
- The NIFTY script's expiry selection could return `None` through a fall-through path and
  silently subscribe to nothing; expiry resolution now always returns a usable expiry or
  reports why it cannot.
- Echo heartbeats are answered on both profiles. Only the NIFTY script did this, which is
  why the SENSEX one was prone to idle disconnects.
- The Zerodha instrument-dump lookup is gone. Expiry comes from the GDFL instrument master,
  or from `options.expiry` when you need to pin one.

## Security

- No credentials in the repository. `.gitignore` covers `.env`, `data/`, `*.csv`, and `legacy/`.
- The API key is stripped from logged URLs.
- Table names from configuration are validated and quoted before reaching the server.
- `feed.verify_tls` defaults to true. Disable it only for a server with a self-signed
  certificate, and only knowing it removes protection against interception.

If a key was ever committed anywhere, rotate it — history is public once pushed.

## License

MIT — see [LICENSE](LICENSE).

Not affiliated with Global Datafeeds. A GDFL subscription and its entitlements are required;
what you can subscribe to is set by your plan.
