# GDFL NIFTY — WebSockets, 1-second + 1-minute

Deployment folder for the **NIFTY 50** feed. Everything specific to NIFTY lives here;
the ingestion engine itself is the shared [`gdfl_feed`](../src/gdfl_feed) package at the
repository root, so a fix there applies to every index.

| File | Purpose |
| --- | --- |
| `config.yaml` | Instruments, strike window, ClickHouse tables, batching |
| `.env.example` | Credential template — copy to `../.env` and fill in |
| `run.sh` | Start the feed, or run `check` / `init-schema` |
| `schema.sql` | The four ClickHouse tables with NIFTY names, ready to paste |
| `docker-compose.yml` | Feed + ClickHouse, containerised |
| `gdfl-nifty.service` | systemd unit for a always-on server |

## What it records

Spot **NIFTY** on `NSE_IDX` plus its **NFO** option chain — the nearest expiry, strikes
within ±700 points of the live spot level, both CE and PE, capped at 100 symbols.

| Resolution | Datasets | ClickHouse table |
| --- | --- | --- |
| ~1-second ticks | `spot_tick` | `gdfl_nifty_spot_sec` |
| | `option_tick` | `gdfl_nifty_options_sec` |
| 1-minute bars | `spot_bar` | `gdfl_nifty_spot_min` |
| | `option_bar` | `gdfl_nifty_options_min` |

Every record is also appended to `data/nifty_<dataset>_<date>.csv` as a backup.

Writing into pre-existing tables is a matter of changing `clickhouse.tables` in
`config.yaml` — hyphenated legacy names such as `gdfl-spot-sec` are valid.

## Running it

```bash
cd ..                          # repository root
make install                   # once: venv + package
cp .env.example .env           # once: fill in GDFL_API_KEY and GDFL_WS_URL
cd - >/dev/null

./run.sh init-schema           # create the four ClickHouse tables
./run.sh check                 # validate config, database and disk
./run.sh                       # stream until Ctrl-C
```

Add `--log-level DEBUG` to see every record as it is stored:

```bash
./run.sh run --log-level DEBUG
```

### Docker

```bash
docker compose up -d
docker compose logs -f nifty-feed
```

### systemd

```bash
sudo cp gdfl-nifty.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now gdfl-nifty
journalctl -u gdfl-nifty -f
```

Put the credentials in `/etc/gdfl-feed/nifty.env` (`chmod 600`, owned by root), never in
this folder.

## Tuning

The settings you are most likely to change, all in `config.yaml`:

| Setting | Default | Notes |
| --- | --- | --- |
| `options.strike_radius` | `700` | Points either side of spot |
| `options.strike_step` | `50` | The NIFTY strike grid |
| `options.expiry` | `nearest` | Or pin one, e.g. `2026-05-07` |
| `options.max_symbols` | `100` | Subscription cap; contracts nearest the money win |
| `clickhouse.batch_rows` | `500` | Larger batches, fewer parts |
| `clickhouse.batch_seconds` | `2.0` | Also the worst-case data loss on a hard kill |
| `runtime.stats_interval_seconds` | `60` | Throughput logging cadence |

Widening the strike window past `max_symbols` does not add contracts — it only shifts
which ones are dropped. Raise both together.

## Notes

- The strike window is anchored to the live spot level at startup. Restart the feed if the
  index moves far enough that the window no longer covers the money.
- Before the market opens there is no spot tick, so the window is centred on the middle of
  the listed chain instead and a warning is logged.
- `SIGINT`/`SIGTERM` flush both sinks before exit, so restarts cost no data.

Full documentation, architecture and operational behaviour: [`../README.md`](../README.md).
