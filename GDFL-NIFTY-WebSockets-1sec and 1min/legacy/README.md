# Legacy — original NIFTY script

`gdfl_nifty-1sec and 1min_final.py` is the original standalone script this project
replaced. It is kept for reference only: to compare field mappings, or to check what the
old behaviour was when a number looks unfamiliar.

**Nothing here runs, and nothing imports it.** It is not installed, not tested, and not
covered by CI. Use `../run.sh` for anything real.

## Credentials

The three credential constants near the top are masked placeholders:

```python
API_KEY = "***********************"
WS_URL  = "***********************"
WSS_URL = "***********************"
```

**Do not paste real values back in.** This file is committed, so a real key here becomes
public the moment it is pushed — and stays in git history afterwards even if deleted. The
live feed reads `GDFL_API_KEY` and `GDFL_WS_URL` from the environment; see `../.env.example`.

## What changed

The differences that affect recorded data, in the order they matter:

| Behaviour | Original script | This project |
| --- | --- | --- |
| `max_symbols` cap | Truncated a strike-sorted list, keeping only the deepest out-of-the-money calls | Keeps the contracts nearest the money |
| Expiry selection | Could fall through and return `None`, silently subscribing to nothing | Always returns a usable expiry, or reports why it cannot |
| ClickHouse writes | One insert per tick — exhausts the merge scheduler (`TOO_MANY_PARTS`) | Batched, and executed off the socket thread |
| CSV files | Opened with `"w"`; a restart erased the session so far | Append, rotated daily |
| Expiry source | Read `zerodha_instruments.csv`, an external file | The GDFL instrument master, or a pinned `options.expiry` |
| Reconnect | Resubscribed, but state was rebuilt ad hoc | Every subscription is replayed; a rejected key fails fast |
| Shutdown | Buffers could be lost | `SIGINT`/`SIGTERM` flush both sinks first |
| Credentials | Hardcoded at the top of the file | Environment only |

**Column names and order are unchanged**, so tables written by the old script are still
written correctly by this one — point `clickhouse.tables` in `../config.yaml` at them.
