"""
GDFL Real-time — SENSEX (1-sec + 1-min)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Spot    : SENSEX (BSE_IDX)
Options : SENSEX strikes 76000–77100, nearest weekly expiry (BFO)

1-sec  (SubscribeRealtime)   → RealtimeResult        → gdfl-spot-sec    / gdfl-options-sec
1-min  (SubscribeSnapshot)   → RealtimeSnapshotResult → sensex-spot      / sensex-options

CSV backup:
  sensex_spot_ticks.csv    (1-sec)
  sensex_options_ticks.csv (1-sec)
  sensex_spot_1min.csv     (1-min)
  sensex_options_1min.csv  (1-min)
"""
import asyncio
import csv
import json
import websockets
from datetime import datetime
from typing import Dict, List, Optional, Tuple

try:
    import clickhouse_connect
    HAS_CLICKHOUSE = True
except ImportError:
    HAS_CLICKHOUSE = False

try:
    from zoneinfo import ZoneInfo
    IST = ZoneInfo("Asia/Kolkata")
    UTC = ZoneInfo("UTC")
except ImportError:
    IST = UTC = None


# ── config ────────────────────────────────────────────────────────────────────
API_KEY = "***********************"
WS_URL = "***********************"
WSS_URL = "***********************"

SPOT_SYMBOL   = "SENSEX"
SPOT_EXCHANGE = "BSE_IDX"
OPT_EXCHANGE  = "BFO"
OPT_PRODUCT   = "SENSEX"
STRIKE_RADIUS = 1500          # ± points around spot LTP

CH_HOST = "localhost"
CH_PORT = 8123
CH_USER = "viewer"
CH_PASS = ""
CH_DB   = "default"

# 1-sec tables
SEC_SPOT_TABLE = "gdfl-spot-sec"
SEC_OPT_TABLE  = "gdfl-options-sec"

# 1-min tables (existing)
MIN_SPOT_TABLE = "sensex-spot"
MIN_OPT_TABLE  = "sensex-options"

# ── column definitions ────────────────────────────────────────────────────────

# 1-sec spot  (gdfl-spot-sec)
SEC_SPOT_COLS = [
    "time_date", "symbol", "ltp",
    "open", "high", "low", "prev_close",
    "change", "change_pct",
]

# 1-sec options  (gdfl-options-sec)
SEC_OPT_COLS = [
    "time_date", "symbol", "expiry", "strike", "option_type",
    "ltp", "bid", "bid_qty", "ask", "ask_qty",
    "open", "high", "low", "prev_close",
    "volume", "tick_volume", "oi", "oi_change", "vwap",
]

# 1-min spot  (sensex-spot)
MIN_SPOT_COLS = [
    "time_date", "stock_code",
    "open", "high", "low", "close", "volume",
]

# 1-min options  (sensex-options)
MIN_OPT_COLS = [
    "time_date", "strike", "right", "expiry_date",
    "open", "high", "low", "close",
]


# ── helpers ───────────────────────────────────────────────────────────────────

def epoch_to_ist(epoch_sec: float) -> datetime:
    if not epoch_sec:
        return datetime.now()
    try:
        if IST and UTC:
            return (datetime.fromtimestamp(epoch_sec, tz=UTC)
                    .astimezone(IST).replace(tzinfo=None))
    except Exception:
        pass
    return datetime.fromtimestamp(epoch_sec)


def find_nearest_expiry(instruments: List[Dict]) -> Optional[str]:
    today = datetime.now().date()
    nearest, min_days = None, float("inf")
    for inst in instruments:
        expiry_str = inst.get("Expiry", "").strip()
        if not expiry_str:
            continue
        try:
            exp_date = datetime.strptime(expiry_str, "%d%b%Y").date()
            if exp_date >= today:
                days = (exp_date - today).days
                if days < min_days:
                    min_days, nearest = days, expiry_str
        except ValueError:
            continue
    return nearest


def filter_options(instruments: List[Dict], strike_min: float, strike_max: float) -> Tuple[List[str], Dict[str, Dict]]:
    nearest = find_nearest_expiry(instruments)
    if not nearest:
        print("  ⚠️  No expiry found for SENSEX")
        return [], {}

    print(f"  SENSEX nearest expiry → {nearest}")
    identifiers, meta = [], {}

    for inst in instruments:
        if inst.get("Expiry", "").strip() != nearest:
            continue
        ot = inst.get("OptionType", "").strip()
        if ot not in ("CE", "PE"):
            continue
        strike = float(inst.get("StrikePrice", 0) or 0)
        if not (strike_min <= strike <= strike_max):
            continue
        ident = inst.get("Identifier", "").strip()
        if not ident:
            continue
        try:
            exp_date = datetime.strptime(nearest, "%d%b%Y").date()
        except ValueError:
            continue
        identifiers.append(ident)
        meta[ident] = {
            "expiry":      exp_date,
            "expiry_str":  str(exp_date),
            "strike":      strike,
            "option_type": ot,
        }

    print(f"  SENSEX options filtered → {len(identifiers)} symbols "
          f"(strikes {strike_min:.0f}–{strike_max:.0f}, CE+PE)")
    return identifiers, meta


# ── WebSocket helpers ─────────────────────────────────────────────────────────

async def make_ws():
    uri = f"{WS_URL}?api_key={API_KEY}"
    print(f"Connecting → {uri}")
    ws = await websockets.connect(uri, ping_interval=None, max_size=100 * 1024 * 1024)
    print("✓ Connected")
    return ws


async def authenticate(ws) -> bool:
    await ws.send(json.dumps({"MessageType": "Authenticate", "Password": API_KEY}))
    for _ in range(20):
        try:
            data = json.loads(await asyncio.wait_for(ws.recv(), timeout=3.0))
            if data.get("MessageType") == "AuthenticateResult":
                ok = data.get("Complete") is True
                print("✓ Authenticated!" if ok else f"✗ Auth failed: {data}")
                return ok
        except asyncio.TimeoutError:
            continue
    return False


async def get_instruments(ws) -> List[Dict]:
    await ws.send(json.dumps({
        "MessageType": "GetInstruments",
        "Exchange": OPT_EXCHANGE,
        "Product": OPT_PRODUCT,
        "OnlyActive": True,
        "detailedInfo": False,
    }))
    for _ in range(30):
        try:
            data = json.loads(await asyncio.wait_for(ws.recv(), timeout=15.0))
            if data.get("MessageType") == "InstrumentsResult":
                result = data.get("Result", data.get("Instruments", []))
                print(f"  ✓ {OPT_EXCHANGE}/{OPT_PRODUCT}: {len(result)} instruments")
                return result
        except (asyncio.TimeoutError, websockets.exceptions.ConnectionClosed):
            continue
    return []


async def sub_realtime(ws, exchange: str, symbol: str, unsub: bool = False):
    await ws.send(json.dumps({
        "MessageType": "SubscribeRealtime",
        "Exchange": exchange,
        "InstrumentIdentifier": symbol,
        "Unsubscribe": "true" if unsub else "false",
    }))


async def sub_snapshot(ws, exchange: str, symbol: str, unsub: bool = False):
    await ws.send(json.dumps({
        "MessageType": "SubscribeSnapshot",
        "Exchange": exchange,
        "InstrumentIdentifier": symbol,
        "Period": 1,
        "Periodicity": "MINUTE",
        "Unsubscribe": "true" if unsub else "false",
    }))


# ── ClickHouse ────────────────────────────────────────────────────────────────

def init_clickhouse():
    if not HAS_CLICKHOUSE:
        print("⚠️  clickhouse_connect not installed — CSV only")
        return None
    try:
        client = clickhouse_connect.get_client(
            host=CH_HOST, port=CH_PORT,
            username=CH_USER, password=CH_PASS,
            database=CH_DB,
        )
        client.query("SELECT 1")
        print("✓ ClickHouse connected")
        return client
    except Exception as e:
        print(f"⚠️  ClickHouse unavailable: {e} — CSV only")
        return None


# ── handler ───────────────────────────────────────────────────────────────────

class SensexHandler:
    def __init__(self, options_meta: Dict[str, Dict], ch_client):
        self.options_meta = options_meta
        self.ch = ch_client
        self._open_csv()

    def _open_csv(self):
        # 1-sec CSVs
        self._sec_spot_f = open("sensex_spot_ticks.csv",    "w", newline="", encoding="utf-8")
        self._sec_opts_f = open("sensex_options_ticks.csv", "w", newline="", encoding="utf-8")
        self._sec_spot_w = csv.DictWriter(self._sec_spot_f, fieldnames=SEC_SPOT_COLS)
        self._sec_opts_w = csv.DictWriter(self._sec_opts_f, fieldnames=SEC_OPT_COLS)
        self._sec_spot_w.writeheader(); self._sec_spot_f.flush()
        self._sec_opts_w.writeheader(); self._sec_opts_f.flush()

        # 1-min CSVs
        self._min_spot_f = open("sensex_spot_1min.csv",    "w", newline="", encoding="utf-8")
        self._min_opts_f = open("sensex_options_1min.csv", "w", newline="", encoding="utf-8")
        self._min_spot_w = csv.DictWriter(self._min_spot_f, fieldnames=MIN_SPOT_COLS)
        self._min_opts_w = csv.DictWriter(self._min_opts_f, fieldnames=MIN_OPT_COLS)
        self._min_spot_w.writeheader(); self._min_spot_f.flush()
        self._min_opts_w.writeheader(); self._min_opts_f.flush()

        print("✓ 1-sec CSV → sensex_spot_ticks.csv, sensex_options_ticks.csv")
        print("✓ 1-min CSV → sensex_spot_1min.csv,  sensex_options_1min.csv")

    def close(self):
        for f in (self._sec_spot_f, self._sec_opts_f,
                  self._min_spot_f, self._min_opts_f):
            f.close()
        if self.ch:
            try:
                self.ch.close()
            except Exception:
                pass

    # ── route incoming messages ───────────────────────────────────────────────

    def handle(self, raw: str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return

        mt     = data.get("MessageType", "")
        symbol = data.get("InstrumentIdentifier", "")

        # Always use LastTradeTime — actual trade/bar time from exchange
        ts = epoch_to_ist(data.get("LastTradeTime", 0))

        if mt == "RealtimeResult":
            # ── 1-sec tick ────────────────────────────────────────────────────
            if symbol == SPOT_SYMBOL:
                self._sec_spot(data, ts)
            elif symbol in self.options_meta:
                self._sec_option(data, symbol, ts)

        elif mt in ("RealtimeSnapshotResult", "SnapshotResult"):
            # ── 1-min OHLC bar ────────────────────────────────────────────────
            if symbol == SPOT_SYMBOL:
                self._min_spot(data, ts)
            elif symbol in self.options_meta:
                self._min_option(data, symbol, ts)

    # ── 1-sec spot ────────────────────────────────────────────────────────────

    def _sec_spot(self, d: Dict, ts: datetime):
        ltp  = float(d.get("LastTradePrice", 0) or 0)
        o    = float(d.get("Open",  0) or 0)
        h    = float(d.get("High",  0) or 0)
        l    = float(d.get("Low",   0) or 0)
        pc   = float(d.get("Close", 0) or 0)
        chg  = float(d.get("PriceChange", 0) or 0)
        chgp = float(d.get("PriceChangePercentage", 0) or 0)

        print(f"[1S SPOT ] {ts.strftime('%H:%M:%S')}  "
              f"LTP={ltp:.2f}  Chg={chg:+.2f} ({chgp:+.2f}%)")

        if self.ch:
            try:
                self.ch.insert(f"`{SEC_SPOT_TABLE}`",
                    [[ts, SPOT_SYMBOL, ltp, o, h, l, pc, chg, chgp]],
                    column_names=SEC_SPOT_COLS)
            except Exception as e:
                print(f"  ⚠️  CH 1s spot: {e}")

        try:
            self._sec_spot_w.writerow({
                "time_date": ts.strftime("%Y-%m-%d %H:%M:%S"),
                "symbol": SPOT_SYMBOL, "ltp": ltp,
                "open": o, "high": h, "low": l, "prev_close": pc,
                "change": chg, "change_pct": chgp,
            })
            self._sec_spot_f.flush()
        except Exception as e:
            print(f"  ⚠️  CSV 1s spot: {e}")

    # ── 1-sec options ─────────────────────────────────────────────────────────

    def _sec_option(self, d: Dict, symbol: str, ts: datetime):
        m    = self.options_meta[symbol]
        ltp  = float(d.get("LastTradePrice", 0) or 0)
        bid  = float(d.get("BuyPrice",  0) or 0)
        bq   = int(d.get("BuyQty",   0) or 0)
        ask  = float(d.get("SellPrice", 0) or 0)
        aq   = int(d.get("SellQty",  0) or 0)
        o    = float(d.get("Open",  0) or 0)
        h    = float(d.get("High",  0) or 0)
        l    = float(d.get("Low",   0) or 0)
        pc   = float(d.get("Close", 0) or 0)
        vol  = int(d.get("TotalQtyTraded",     0) or 0)
        tvol = int(d.get("LastTradeQty",        0) or 0)
        oi   = int(d.get("OpenInterest",        0) or 0)
        oic  = int(d.get("OpenInterestChange",  0) or 0)
        vwap = float(d.get("AverageTradedPrice",0) or 0)

        print(f"[1S OPT  ] {m['strike']:.0f}{m['option_type']}  "
              f"{ts.strftime('%H:%M:%S')}  "
              f"LTP={ltp:.2f}  Bid={bid:.2f}  Ask={ask:.2f}  OI={oi:,}")

        if self.ch:
            try:
                self.ch.insert(f"`{SEC_OPT_TABLE}`",
                    [[ts, symbol, m["expiry"], m["strike"], m["option_type"],
                      ltp, bid, bq, ask, aq, o, h, l, pc,
                      vol, tvol, oi, oic, vwap]],
                    column_names=SEC_OPT_COLS)
            except Exception as e:
                print(f"  ⚠️  CH 1s options: {e}")

        try:
            self._sec_opts_w.writerow({
                "time_date": ts.strftime("%Y-%m-%d %H:%M:%S"),
                "symbol": symbol,
                "expiry": str(m["expiry"]),
                "strike": m["strike"], "option_type": m["option_type"],
                "ltp": ltp, "bid": bid, "bid_qty": bq,
                "ask": ask, "ask_qty": aq,
                "open": o, "high": h, "low": l, "prev_close": pc,
                "volume": vol, "tick_volume": tvol,
                "oi": oi, "oi_change": oic, "vwap": vwap,
            })
            self._sec_opts_f.flush()
        except Exception as e:
            print(f"  ⚠️  CSV 1s options: {e}")

    # ── 1-min spot ────────────────────────────────────────────────────────────

    def _min_spot(self, d: Dict, ts: datetime):
        o   = float(d.get("Open",  0) or 0)
        h   = float(d.get("High",  0) or 0)
        l   = float(d.get("Low",   0) or 0)
        c   = float(d.get("Close", d.get("LastTradePrice", 0)) or 0)
        vol = int(d.get("Volume", d.get("TotalQtyTraded", 0)) or 0)

        print(f"[1M SPOT ] {ts.strftime('%H:%M:%S')}  "
              f"O={o:.2f}  H={h:.2f}  L={l:.2f}  C={c:.2f}  V={vol:,}")

        if self.ch:
            try:
                self.ch.insert(f"`{MIN_SPOT_TABLE}`",
                    [[ts, SPOT_SYMBOL, o, h, l, c, vol]],
                    column_names=MIN_SPOT_COLS)
            except Exception as e:
                print(f"  ⚠️  CH 1m spot: {e}")

        try:
            self._min_spot_w.writerow({
                "time_date": ts.strftime("%Y-%m-%d %H:%M:%S"),
                "stock_code": SPOT_SYMBOL,
                "open": o, "high": h, "low": l, "close": c, "volume": vol,
            })
            self._min_spot_f.flush()
        except Exception as e:
            print(f"  ⚠️  CSV 1m spot: {e}")

    # ── 1-min options ─────────────────────────────────────────────────────────

    def _min_option(self, d: Dict, symbol: str, ts: datetime):
        m   = self.options_meta[symbol]
        o   = float(d.get("Open",  0) or 0)
        h   = float(d.get("High",  0) or 0)
        l   = float(d.get("Low",   0) or 0)
        c   = float(d.get("Close", d.get("LastTradePrice", 0)) or 0)

        print(f"[1M OPT  ] {m['strike']:.0f}{m['option_type']}  "
              f"{ts.strftime('%H:%M:%S')}  "
              f"O={o:.2f}  H={h:.2f}  L={l:.2f}  C={c:.2f}")

        if self.ch:
            try:
                self.ch.insert(f"`{MIN_OPT_TABLE}`",
                    [[ts, m["strike"], m["option_type"], m["expiry_str"],
                      o, h, l, c]],
                    column_names=MIN_OPT_COLS)
            except Exception as e:
                print(f"  ⚠️  CH 1m options: {e}")

        try:
            self._min_opts_w.writerow({
                "time_date":   ts.strftime("%Y-%m-%d %H:%M:%S"),
                "strike":      m["strike"],
                "right":       m["option_type"],
                "expiry_date": m["expiry_str"],
                "open": o, "high": h, "low": l, "close": c,
            })
            self._min_opts_f.flush()
        except Exception as e:
            print(f"  ⚠️  CSV 1m options: {e}")


# ── main ──────────────────────────────────────────────────────────────────────

async def run():
    print("=" * 60)
    print("GDFL — SENSEX  (1-sec ticks  +  1-min OHLC)")
    print(f"  Spot    : {SPOT_SYMBOL} ({SPOT_EXCHANGE})")
    print(f"  Options : {OPT_PRODUCT} spot ± {STRIKE_RADIUS} pts ({OPT_EXCHANGE})")
    print(f"  1-sec → {SEC_SPOT_TABLE} / {SEC_OPT_TABLE}")
    print(f"  1-min → {MIN_SPOT_TABLE} / {MIN_OPT_TABLE}")
    print("=" * 60)

    ch = init_clickhouse()

    ws = await make_ws()
    if not await authenticate(ws):
        print("✗ Authentication failed")
        return

    # ── Step 1: subscribe spot realtime and wait for first tick ───────────────
    print("\nSubscribing SENSEX spot to detect current level...")
    await sub_realtime(ws, SPOT_EXCHANGE, SPOT_SYMBOL)

    spot_ltp = None
    print("Waiting for first SENSEX spot tick...")
    for _ in range(120):
        try:
            data = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
            if (data.get("MessageType") == "RealtimeResult" and
                    data.get("InstrumentIdentifier") == SPOT_SYMBOL):
                spot_ltp = float(data.get("LastTradePrice", 0) or 0)
                if spot_ltp > 0:
                    print(f"  ✓ SENSEX spot LTP = {spot_ltp:.2f}")
                    break
        except asyncio.TimeoutError:
            continue

    if not spot_ltp:
        print("✗ Could not get spot LTP — aborting")
        return

    # ── Step 2: compute dynamic strike range (rounded to nearest 100) ─────────
    strike_min = round((spot_ltp - STRIKE_RADIUS) / 100) * 100
    strike_max = round((spot_ltp + STRIKE_RADIUS) / 100) * 100
    print(f"  Strike range: {strike_min:.0f} – {strike_max:.0f}  (spot ± {STRIKE_RADIUS})")

    # ── Step 3: fetch instruments and filter options ───────────────────────────
    print("\nFetching SENSEX instruments...")
    instruments = await get_instruments(ws)
    opt_ids, opt_meta = filter_options(instruments, strike_min, strike_max)

    opt_subs = [(OPT_EXCHANGE, s) for s in opt_ids]
    all_subs  = [(SPOT_EXCHANGE, SPOT_SYMBOL)] + opt_subs
    print(f"\nTotal symbols : {len(all_subs)}  (1 spot + {len(opt_ids)} options)")
    print(f"Subscriptions : {len(all_subs) * 2} total  "
          f"({len(all_subs)} realtime + {len(all_subs)} snapshot)")

    # ── Step 4: subscribe options realtime (spot already subscribed) ──────────
    print("\nSubscribing SubscribeRealtime (1-sec) for options...")
    for exch, sym in opt_subs:
        await sub_realtime(ws, exch, sym)
        await asyncio.sleep(0.02)

    # Subscribe SNAPSHOT (1-min) for all symbols including spot
    print("Subscribing SubscribeSnapshot MINUTE (1-min)...")
    for exch, sym in all_subs:
        await sub_snapshot(ws, exch, sym)
        await asyncio.sleep(0.02)

    print("✓ All subscriptions sent\n")

    handler = SensexHandler(opt_meta, ch)

    print("=" * 60)
    print("Streaming  1-sec ticks + 1-min bars — Ctrl+C to stop")
    print("=" * 60 + "\n")

    try:
        while True:
            try:
                handler.handle(await asyncio.wait_for(ws.recv(), timeout=5.0))
            except asyncio.TimeoutError:
                continue
            except websockets.exceptions.ConnectionClosed:
                print("\n⚠️  Disconnected — reconnecting in 5s...")
                await asyncio.sleep(5)
                ws = await make_ws()
                if not await authenticate(ws):
                    break
                for exch, sym in all_subs:
                    await sub_realtime(ws, exch, sym)
                    await asyncio.sleep(0.02)
                for exch, sym in all_subs:
                    await sub_snapshot(ws, exch, sym)
                    await asyncio.sleep(0.02)
                print("✓ Resubscribed\n")
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        handler.close()
        await ws.close()


if __name__ == "__main__":
    asyncio.run(run())
