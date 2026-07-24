# Legacy — original capture script

`capture_nifty_today.py` is the original single-file script this project
replaced. It is kept for reference only: to compare behaviour, or to check the
symbol grammar against the packaged version.

**Nothing here runs, and nothing imports it.** It is not installed, not tested,
and not covered by CI. Use `nubra-capture` (or `../run` via the Makefile) for
anything real.

## Credentials

The script reads `PHONE_NO`, `MPIN` and `TOTP_SECRET` from a `.env` beside it and
enters the OTP interactively — it contains no hardcoded secrets, which is why it
is safe to commit. Do not paste real values into it.

Note that the Nubra SDK writes a token cache, `auth_data.db`, into the working
directory when this runs. **That file holds live session tokens and must never
be committed** — it is git-ignored at the project root.

## What changed in the packaged version

| Aspect | Original script | This project |
| --- | --- | --- |
| Structure | One 625-line file | Modules split by concern (`symbols`, `market`, `fetch`, `universe`, `capture`, …) |
| Testing | None | Unit tests for symbols, windows, rate limiting, frames, universe, config |
| Config | Argparse + module constants | Validated, frozen `CaptureConfig`; bad inputs fail at startup |
| Credentials | Env via SDK | Env only, with a redacted startup banner |
| Token cache | Written to CWD | Written to a known, git-ignored credential dir |
| Shutdown | Final fetch on `Ctrl-C` | Final fetch on `SIGINT` **and** `SIGTERM` |
| Logging | `print` | `logging`, text or JSON |

The **output schema (22 columns), symbol grammar, paise→rupee scaling, rate
budget and atomic-write behaviour are unchanged**, so files produced by either
version are interchangeable.
