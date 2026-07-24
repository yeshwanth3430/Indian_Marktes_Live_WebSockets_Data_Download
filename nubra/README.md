# nubra-capture

Poll-based intraday capture of **NIFTY futures and options** from
[Nubra](https://nubra.io/) into one Parquet file per day.

The Nubra SDK serves *historical* bars, not a live stream, so this captures the
day by re-fetching the whole session so far on a fixed interval and rewriting the
day's Parquet **atomically**. That makes it restart-safe: a crash or redeploy
loses nothing, because the next cycle refetches the full day.

Output is a fixed **22-column** schema matching the wider pipeline's `data_1m`
layout, so a day captured here can be merged with pipeline data later.

---

## What it captures

- **Futures** — the next *N* monthly expiries (default 3).
- **Options** — CE and PE, ATM ± *N* strikes (default 15 → 31 strikes), for the
  nearest *N* expiries (default 1).
- **Interval** — 1-second by default; 1-minute keeps greeks and IV.

The strike grid, ATM, spot and expiry list all come from one live `option_chain`
call — no stale instrument dump — and the strike step is inferred from the chain
rather than hard-coded.

## Quick start

```bash
make install-live            # venv + package + the Nubra SDK
cp .env.example .env         # then fill in PHONE_NO and MPIN
$EDITOR .env

nubra-capture --dry-run      # print the universe, fetch nothing
nubra-capture                # capture today at 1s until 15:32 IST
```

The one-time login code is entered interactively. For an unattended/scheduled
run, set `TOTP_SECRET` in `.env` and pass `--login-mode totp`.

> Development only needs `make install` — the package, its pure logic and its
> tests import and run **without** the Nubra SDK or pandas' heavier extras.

## Commands

```
nubra-capture                          # capture today (1s), until 15:32 IST
nubra-capture --strikes 25 --expiries 2 --poll 60
nubra-capture --interval 1m            # 1m also carries greeks / IV
nubra-capture --dry-run                # resolve + print the universe, then exit
nubra-capture --preflight              # auth + discovery + one probe fetch, then exit
```

| Flag | Default | Meaning |
| --- | --- | --- |
| `--strikes` | `15` | Strikes either side of ATM |
| `--expiries` | `1` | Nearest option expiries to capture |
| `--fut-months` | `3` | Monthly futures to capture |
| `--interval` | `1s` | `1s` or `1m` (1m adds greeks/IV) |
| `--poll` | `60` | Seconds between refresh cycles |
| `--until` | `15:32` | Stop time, IST `HH:MM` |
| `--login-mode` | `otp` | `otp` prompts once; `totp` auto-uses `TOTP_SECRET` |
| `--out` | `.` | Output directory |
| `--csv` | off | Also write a `.csv` beside the Parquet |
| `--log-format` | `text` | `text`, or `json` for log shippers |

### Rate budget

Nubra caps requests at ~60/min and serves ≤5 instruments per call. The defaults
(1 expiry × 31 strikes × 2 legs + 3 futures = 65 instruments → 13 calls/cycle)
sit comfortably under the self-imposed 45/min ceiling. Before raising `--strikes`
or `--expiries`, keep

```
instruments      = expiries × (2·strikes + 1) × 2  +  fut_months
calls_per_cycle  = ceil(instruments / 5)
```

so that `calls_per_cycle × (60 / 45)` stays well under `--poll`.

## Output

One file per day: `<out>/<YYYY-MM-DD>.parquet`, rewritten every cycle via a temp
file + atomic rename (so a reader never sees a partial file, and a crash cannot
corrupt the previous good day). Columns:

```
datetime_IST, symbol, expiry, strike, instrument_type,
open, high, low, close, l1bid, l1ask,
cumulative_volume, cumulative_volume_premium, cumulative_oi, cumulative_volume_delta,
theta, delta, gamma, vega, iv_bid, iv_ask, iv_mid
```

Money and strikes arrive from Nubra in **paise** and are stored in **rupees**.
`datetime_IST` is timezone-aware IST. Fields the SDK does not return for a
contract become all-NaN columns, never dropped — every contract has the same 22.

## Configuration & credentials

Credentials come **only** from the environment — never from a tracked file:

| Variable | Purpose |
| --- | --- |
| `PHONE_NO` | Registered Nubra phone number |
| `MPIN` | Login MPIN |
| `TOTP_SECRET` | Optional; required only for `--login-mode totp` |

See `.env.example`; `.env` is git-ignored. The `describe()` banner and the logs
never print a secret — the phone number is shown as `*******10`.

> **The SDK writes a token cache, `auth_data.db`, into the credential directory.
> It holds live session tokens.** It (and its `-shm`/`-wal` sidecars) are
> git-ignored — never commit it. If one is ever exposed, log out of Nubra to
> invalidate the session.

## Development

```bash
make install    # venv + package + dev tooling (no SDK needed)
make check      # ruff + mypy (strict) + pytest
make test
make format
```

The design puts every decision worth testing into a pure function, so the test
suite runs with no live feed and no SDK:

```
symbols.py    Nubra symbol grammar; weekly/monthly expiry classification
market.py     IST session windows and countdowns
ratelimit.py  sliding-window limiter (injectable clock)
frames.py     SDK response → the fixed 22-column frame; atomic write
universe.py   strike/expiry selection from a chain snapshot
config.py     env + CLI → validated, frozen settings
auth.py       SDK login (lazy import), TOTP prompt answering
fetch.py      batched, rate-limited, retried historical fetches
capture.py    the discover → poll → rewrite loop, with graceful shutdown
cli.py        argument parsing and modes
```

`auth.py`, `fetch.py`, `universe.discover` and `capture.py` touch the SDK and
are exercised in a live run; everything else is unit-tested.

## Migrating from the original script

The original `capture_nifty_today.py` is kept in [`legacy/`](legacy/) for
reference. Behaviour is preserved; the differences are structural: credentials
now come only from the environment (they were read from a `.env` before, which
was fine, but the token cache is now explicitly git-ignored), the monolith is
split into testable modules, config is validated up front, shutdown flushes a
final fetch on `SIGTERM` as well as `SIGINT`, and the symbol/window/selection
logic has tests.

## License

MIT — see [LICENSE](LICENSE).

Not affiliated with Nubra. A Nubra account and API access are required.
