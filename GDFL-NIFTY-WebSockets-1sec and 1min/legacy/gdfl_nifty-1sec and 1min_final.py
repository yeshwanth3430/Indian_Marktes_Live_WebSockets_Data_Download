"""
GDFL Real-time — NIFTY (1-sec + 1-min)
Spot    : NIFTY (NSE_IDX)
Options : NIFTY (NFO), expiry 07.05.2026, strikes around spot (symbol limit 100)

1-sec  (SubscribeRealtime)    → RealtimeResult         → gdfl-spot-sec / gdfl-options-sec
1-min  (SubscribeSnapshot)    → RealtimeSnapshotResult → nifty-spot    / icici-options

CSV backup:
  nifty_spot_ticks.csv    (1-sec)
  nifty_options_ticks.csv (1-sec)
  nifty_spot_1min.csv     (1-min)
  nifty_options_1min.csv  (1-min)
"""
import asyncio
import csv
import json
import ssl
import sys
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


API_KEY = "***********************"
WS_URL = "***********************"
WSS_URL = "***********************"
USE_WSS = False
WSS_VERIFY_SSL = False
SPOT_ENABLED = True

SPOT_SYMBOL = "NIFTY"
SPOT_EXCHANGE = "NSE_IDX"
OPT_EXCHANGE = "NFO"
OPT_PRODUCT = "NIFTY"
STRIKE_RADIUS = 700
STRIKE_STEP = 50
EXPIRY_OVERRIDE = ""
USE_ZERODHA_EXPIRY = True
ZERODHA_INSTRUMENTS_CSV = "zerodha_instruments.csv"
SYMBOL_LIMIT = 100

CH_HOST = "localhost"
CH_PORT = 8123
CH_USER = "viewer"
CH_PASS = ""
CH_DB = "default"

SEC_SPOT_TABLE = "gdfl-spot-sec"
SEC_OPT_TABLE = "gdfl-options-sec"

MIN_SPOT_TABLE = "nifty-spot"
MIN_OPT_TABLE = "icici-options"

SEC_SPOT_COLS = [
    "time_date", "symbol", "ltp",
    "open", "high", "low", "prev_close",
    "change", "change_pct",
]

SEC_OPT_COLS = [
    "time_date", "symbol", "expiry", "strike", "option_type",
    "ltp", "bid", "bid_qty", "ask", "ask_qty",
    "open", "high", "low", "prev_close",
    "volume", "tick_volume", "oi", "oi_change", "vwap",
]

MIN_SPOT_COLS = [
    "time_date", "stock_code",
    "open", "high", "low", "close", "volume",
]

MIN_OPT_COLS = [
    "time_date", "strike", "right", "expiry_date",
    "open", "high", "low", "close",
]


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


def _expiry_override_to_instruments_format() -> Optional[str]:
    if not EXPIRY_OVERRIDE:
        return None
    try:
        d = datetime.strptime(EXPIRY_OVERRIDE.strip(), "%d.%m.%Y").date()
    except ValueError:
        return None
    return d.strftime("%d%b%Y")


def _zerodha_nearest_nifty_expiry() -> Optional[str]:
    if not USE_ZERODHA_EXPIRY:
        return None
    today = datetime.now().date()
    nearest = None
    try:
        with open(ZERODHA_INSTRUMENTS_CSV, newline="", encoding="utf-8") as f:
            r = csv.DictReader(f)
            for row in r:
                if (row.get("exchange") or "").strip().upper() != "NFO":
                    continue
                if (row.get("name") or "").strip().upper() != "NIFTY":
                    continue
                if (row.get("instrument_type") or "").strip().upper() not in ("CE", "PE"):
                    continue
                exp_s = (row.get("expiry") or "").strip()
                if not exp_s:
                    continue
                try:
                    exp_d = datetime.strptime(exp_s, "%Y-%m-%d").date()
                except ValueError:
                    continue
                if exp_d < today:
                    continue
                if nearest is None or exp_d < nearest:
                    nearest = exp_d
    except FileNotFoundError:
        return None
    except Exception:
        return None
    if not nearest:
        return None
    return nearest.strftime("%d%b%Y")



def get_target_expiry(instruments: List[Dict]) -> Optional[str]:
    override = _expiry_override_to_instruments_format()
    if override:
        override_u = override.upper()
        for inst in instruments:
            exp = (inst.get("Expiry", "") or "").strip()
            if exp.upper() == override_u:
                return exp
        print(f"  ⚠️  Expiry not found in instruments: {EXPIRY_OVERRIDE} ({override})")
        nearest = find_nearest_expiry(instruments)
        if nearest:
            print(f"  → Falling back to nearest expiry: {nearest}")

    zexp = _zerodha_nearest_nifty_expiry()
    if zexp:
        zexp_u = zexp.upper()
        for inst in instruments:
            exp = (inst.get("Expiry", "") or "").strip()
            if exp.upper() == zexp_u:
                return exp
        print(f"  ⚠️  Zerodha expiry not found in instruments: {zexp}")

        return nearest


def _compute_strike_window_from_chain(instruments: List[Dict], expiry: str) -> Tuple[float, float]:
    strikes: List[float] = []
    exp_u = expiry.upper()
    for inst in instruments:
        if (inst.get("Expiry", "") or "").strip().upper() != exp_u:
            continue
        ot = (inst.get("OptionType", "") or "").strip()
        if ot not in ("CE", "PE"):
            continue
        strike = float(inst.get("StrikePrice", 0) or 0)
        if strike > 0:
            strikes.append(strike)
    if not strikes:
        return 0.0, 0.0
    strikes.sort()
    mid = strikes[len(strikes) // 2]
    strike_min = round((mid - STRIKE_RADIUS) / STRIKE_STEP) * STRIKE_STEP
    strike_max = round((mid + STRIKE_RADIUS) / STRIKE_STEP) * STRIKE_STEP
    return strike_min, strike_max



def filter_options(
    instruments: List[Dict],
    strike_min: float,
    strike_max: float,
    include_spot: bool,
) -> Tuple[List[str], Dict[str, Dict]]:
    expiry = get_target_expiry(instruments)
    if not expiry:
        print("  ⚠️  No valid expiry found for NIFTY")
        return [], {}

    print(f"  NIFTY expiry → {expiry}")
    candidates: List[Tuple[float, str, str, str]] = []

    for inst in instruments:
        if (inst.get("Expiry", "") or "").strip().upper() != expiry.upper():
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
        candidates.append((strike, ot, ident, expiry))

    candidates.sort(key=lambda x: (x[0], x[1]))

    options_limit = max(SYMBOL_LIMIT - (1 if include_spot else 0), 0)
    if len(candidates) > options_limit:
        candidates = candidates[:options_limit]
        print(f"  ⚠️  Symbol limit applied: {SYMBOL_LIMIT} (spot 1 + options {options_limit})")

    meta: Dict[str, Dict] = {}
    identifiers: List[str] = []
    for strike, ot, ident, exp_str in candidates:
        try:
            exp_date = datetime.strptime(exp_str, "%d%b%Y").date()
        except ValueError:
            continue
        identifiers.append(ident)
        meta[ident] = {
            "expiry": exp_date,
            "expiry_str": str(exp_date),
            "strike": strike,
            "option_type": ot,
        }

    print(
        f"  NIFTY options filtered → {len(identifiers)} symbols "
        f"(strikes {strike_min:.0f}–{strike_max:.0f}, CE+PE)"
    )
    return identifiers, meta


async def make_ws(use_wss: Optional[bool] = None):
    use_wss_final = USE_WSS if use_wss is None else use_wss
    base = WSS_URL if use_wss_final else WS_URL
    uri = f"{base}?api_key={API_KEY}"
    print(f"Connecting → {uri}")
    ssl_ctx = None
    if use_wss_final:
        if WSS_VERIFY_SSL:
            ssl_ctx = ssl.create_default_context()
        else:
            ssl_ctx = ssl._create_unverified_context()
    ws = await websockets.connect(uri, ping_interval=None, max_size=100 * 1024 * 1024, ssl=ssl_ctx)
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


async def get_instruments_for(ws, exchange: str, product: str) -> Optional[List[Dict]]:
    await ws.send(json.dumps({
        "MessageType": "GetInstruments",
        "Exchange": exchange,
        "Product": product,
        "OnlyActive": True,
        "detailedInfo": False,
    }))
    for _ in range(20):
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=10.0)
        except asyncio.TimeoutError:
            continue

        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue

        mt = data.get("MessageType", "")
        if mt == "Echo":
            try:
                await ws.send(json.dumps({"MessageType": "Echo"}))
            except Exception:
                pass
            continue

        if mt == "InstrumentsResult":
            result = data.get("Result", data.get("Instruments", []))
            return result

    return None


def _summarize_instruments(instruments: List[Dict]) -> str:
    expiries: List[str] = []
    opt_types: set[str] = set()
    for inst in instruments:
        exp = (inst.get("Expiry", "") or "").strip()
        if exp:
            expiries.append(exp)
        ot = (inst.get("OptionType", "") or "").strip()
        if ot:
            opt_types.add(ot)

    expiries_sorted = sorted(set(expiries))
    sample_exp = ", ".join(expiries_sorted[:5]) if expiries_sorted else "-"
    ot_sorted = ", ".join(sorted(opt_types)) if opt_types else "-"
    return f"count={len(instruments)}, option_types=[{ot_sorted}], expiry_sample=[{sample_exp}]"


async def probe_access(ws, label: str):
    pairs = [
        ("NFO", "NIFTY"),
        ("NFO", "BANKNIFTY"),
        ("NFO", "FINNIFTY"),
        ("NFO", "MIDCPNIFTY"),
        ("BFO", "SENSEX"),
        ("BFO", "BANKEX"),
        ("BSE_IDX", "SENSEX"),
        ("NSE_IDX", "NIFTY"),
    ]

    print("=" * 60)
    print(f"PROBE MODE ({label})")
    print("=" * 60)
    any_ok = False
    for exch, prod in pairs:
        res = await get_instruments_for(ws, exch, prod)
        if res is None:
            print(f"- {exch}/{prod}: no response")
            continue
        any_ok = True
        print(f"- {exch}/{prod}: {_summarize_instruments(res)}")

    if not any_ok:
        print("⚠️  No InstrumentsResult received for any pair")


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
        ddls = [
            f"""
            CREATE TABLE IF NOT EXISTS `{SEC_SPOT_TABLE}` (
              time_date   DateTime,
              symbol      String,
              ltp         Float64,
              open        Float64,
              high        Float64,
              low         Float64,
              prev_close  Float64,
              change      Float64,
              change_pct  Float64
            )
            ENGINE = MergeTree
            ORDER BY (symbol, time_date)
            """,
            f"""
            CREATE TABLE IF NOT EXISTS `{SEC_OPT_TABLE}` (
              time_date     DateTime,
              symbol        String,
              expiry        Date,
              strike        Float64,
              option_type   String,
              ltp           Float64,
              bid           Float64,
              bid_qty       Int64,
              ask           Float64,
              ask_qty       Int64,
              open          Float64,
              high          Float64,
              low           Float64,
              prev_close    Float64,
              volume        Int64,
              tick_volume   Int64,
              oi            Int64,
              oi_change     Int64,
              vwap          Float64
            )
            ENGINE = MergeTree
            ORDER BY (symbol, time_date)
            """,
            f"""
            CREATE TABLE IF NOT EXISTS `{MIN_SPOT_TABLE}` (
              time_date   DateTime,
              stock_code  String,
              open        Float64,
              high        Float64,
              low         Float64,
              close       Float64,
              volume      Int64
            )
            ENGINE = MergeTree
            ORDER BY (stock_code, time_date)
            """,
            f"""
            CREATE TABLE IF NOT EXISTS `{MIN_OPT_TABLE}` (
              time_date     DateTime,
              strike        Float64,
              right         String,
              expiry_date   String,
              open          Float64,
              high          Float64,
              low           Float64,
              close         Float64
            )
            ENGINE = MergeTree
            ORDER BY (strike, right, expiry_date, time_date)
            """,
        ]
        for ddl in ddls:
            client.query(ddl)
        print("✓ ClickHouse connected")
        return client
    except Exception as e:
        print(f"⚠️  ClickHouse unavailable: {e} — CSV only")
        return None


class NiftyHandler:
    def __init__(self, options_meta: Dict[str, Dict], ch_client, spot_symbol: Optional[str]):
        self.options_meta = options_meta
        self.ch = ch_client
        self.spot_symbol = (spot_symbol or "").strip()
        self._open_csv()

    def _open_csv(self):
        self._sec_spot_f = open("nifty_spot_ticks.csv", "w", newline="", encoding="utf-8")
        self._sec_opts_f = open("nifty_options_ticks.csv", "w", newline="", encoding="utf-8")
        self._sec_spot_w = csv.DictWriter(self._sec_spot_f, fieldnames=SEC_SPOT_COLS)
        self._sec_opts_w = csv.DictWriter(self._sec_opts_f, fieldnames=SEC_OPT_COLS)
        self._sec_spot_w.writeheader()
        self._sec_spot_f.flush()
        self._sec_opts_w.writeheader()
        self._sec_opts_f.flush()

        self._min_spot_f = open("nifty_spot_1min.csv", "w", newline="", encoding="utf-8")
        self._min_opts_f = open("nifty_options_1min.csv", "w", newline="", encoding="utf-8")
        self._min_spot_w = csv.DictWriter(self._min_spot_f, fieldnames=MIN_SPOT_COLS)
        self._min_opts_w = csv.DictWriter(self._min_opts_f, fieldnames=MIN_OPT_COLS)
        self._min_spot_w.writeheader()
        self._min_spot_f.flush()
        self._min_opts_w.writeheader()
        self._min_opts_f.flush()

        print("✓ 1-sec CSV → nifty_spot_ticks.csv, nifty_options_ticks.csv")
        print("✓ 1-min CSV → nifty_spot_1min.csv,  nifty_options_1min.csv")

    def close(self):
        for f in (self._sec_spot_f, self._sec_opts_f, self._min_spot_f, self._min_opts_f):
            f.close()
        if self.ch:
            try:
                self.ch.close()
            except Exception:
                pass

    def handle(self, raw: str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return

        mt = data.get("MessageType", "")
        symbol = data.get("InstrumentIdentifier", "")
        ts = epoch_to_ist(data.get("LastTradeTime", 0))

        if mt == "RealtimeResult":
            if self.spot_symbol and symbol.upper() == self.spot_symbol.upper():
                self._sec_spot(data, ts)
            elif symbol in self.options_meta:
                self._sec_option(data, symbol, ts)
        elif mt in ("RealtimeSnapshotResult", "SnapshotResult"):
            if self.spot_symbol and symbol.upper() == self.spot_symbol.upper():
                self._min_spot(data, ts)
            elif symbol in self.options_meta:
                self._min_option(data, symbol, ts)

    def _sec_spot(self, d: Dict, ts: datetime):
        ltp = float(d.get("LastTradePrice", 0) or 0)
        o = float(d.get("Open", 0) or 0)
        h = float(d.get("High", 0) or 0)
        l = float(d.get("Low", 0) or 0)
        pc = float(d.get("Close", 0) or 0)
        chg = float(d.get("PriceChange", 0) or 0)
        chgp = float(d.get("PriceChangePercentage", 0) or 0)

        print(f"[1S SPOT ] {ts.strftime('%H:%M:%S')}  LTP={ltp:.2f}  Chg={chg:+.2f} ({chgp:+.2f}%)")

        if self.ch:
            try:
                self.ch.insert(
                    f"`{SEC_SPOT_TABLE}`",
                    [[ts, self.spot_symbol, ltp, o, h, l, pc, chg, chgp]],
                    column_names=SEC_SPOT_COLS,
                )
            except Exception as e:
                print(f"  ⚠️  CH 1s spot: {e}")

        try:
            self._sec_spot_w.writerow({
                "time_date": ts.strftime("%Y-%m-%d %H:%M:%S"),
                "symbol": self.spot_symbol,
                "ltp": ltp,
                "open": o,
                "high": h,
                "low": l,
                "prev_close": pc,
                "change": chg,
                "change_pct": chgp,
            })
            self._sec_spot_f.flush()
        except Exception as e:
            print(f"  ⚠️  CSV 1s spot: {e}")

    def _sec_option(self, d: Dict, symbol: str, ts: datetime):
        m = self.options_meta[symbol]
        ltp = float(d.get("LastTradePrice", 0) or 0)
        bid = float(d.get("BuyPrice", 0) or 0)
        bq = int(d.get("BuyQty", 0) or 0)
        ask = float(d.get("SellPrice", 0) or 0)
        aq = int(d.get("SellQty", 0) or 0)
        o = float(d.get("Open", 0) or 0)
        h = float(d.get("High", 0) or 0)
        l = float(d.get("Low", 0) or 0)
        pc = float(d.get("Close", 0) or 0)
        vol = int(d.get("TotalQtyTraded", 0) or 0)
        tvol = int(d.get("LastTradeQty", 0) or 0)
        oi = int(d.get("OpenInterest", 0) or 0)
        oic = int(d.get("OpenInterestChange", 0) or 0)
        vwap = float(d.get("AverageTradedPrice", 0) or 0)

        print(
            f"[1S OPT  ] {m['strike']:.0f}{m['option_type']}  {ts.strftime('%H:%M:%S')}  "
            f"LTP={ltp:.2f}  Bid={bid:.2f}  Ask={ask:.2f}  OI={oi:,}"
        )

        if self.ch:
            try:
                self.ch.insert(
                    f"`{SEC_OPT_TABLE}`",
                    [[
                        ts, symbol, m["expiry"], m["strike"], m["option_type"],
                        ltp, bid, bq, ask, aq, o, h, l, pc,
                        vol, tvol, oi, oic, vwap,
                    ]],
                    column_names=SEC_OPT_COLS,
                )
            except Exception as e:
                print(f"  ⚠️  CH 1s options: {e}")

        try:
            self._sec_opts_w.writerow({
                "time_date": ts.strftime("%Y-%m-%d %H:%M:%S"),
                "symbol": symbol,
                "expiry": str(m["expiry"]),
                "strike": m["strike"],
                "option_type": m["option_type"],
                "ltp": ltp,
                "bid": bid,
                "bid_qty": bq,
                "ask": ask,
                "ask_qty": aq,
                "open": o,
                "high": h,
                "low": l,
                "prev_close": pc,
                "volume": vol,
                "tick_volume": tvol,
                "oi": oi,
                "oi_change": oic,
                "vwap": vwap,
            })
            self._sec_opts_f.flush()
        except Exception as e:
            print(f"  ⚠️  CSV 1s options: {e}")

    def _min_spot(self, d: Dict, ts: datetime):
        o = float(d.get("Open", 0) or 0)
        h = float(d.get("High", 0) or 0)
        l = float(d.get("Low", 0) or 0)
        c = float(d.get("Close", d.get("LastTradePrice", 0)) or 0)
        vol = int(d.get("Volume", d.get("TotalQtyTraded", 0)) or 0)

        print(f"[1M SPOT ] {ts.strftime('%H:%M:%S')}  O={o:.2f}  H={h:.2f}  L={l:.2f}  C={c:.2f}  V={vol:,}")

        if self.ch:
            try:
                self.ch.insert(
                    f"`{MIN_SPOT_TABLE}`",
                    [[ts, self.spot_symbol, o, h, l, c, vol]],
                    column_names=MIN_SPOT_COLS,
                )
            except Exception as e:
                print(f"  ⚠️  CH 1m spot: {e}")

        try:
            self._min_spot_w.writerow({
                "time_date": ts.strftime("%Y-%m-%d %H:%M:%S"),
                "stock_code": self.spot_symbol,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": vol,
            })
            self._min_spot_f.flush()
        except Exception as e:
            print(f"  ⚠️  CSV 1m spot: {e}")

    def _min_option(self, d: Dict, symbol: str, ts: datetime):
        m = self.options_meta[symbol]
        o = float(d.get("Open", 0) or 0)
        h = float(d.get("High", 0) or 0)
        l = float(d.get("Low", 0) or 0)
        c = float(d.get("Close", d.get("LastTradePrice", 0)) or 0)

        print(
            f"[1M OPT  ] {m['strike']:.0f}{m['option_type']}  {ts.strftime('%H:%M:%S')}  "
            f"O={o:.2f}  H={h:.2f}  L={l:.2f}  C={c:.2f}"
        )

        if self.ch:
            try:
                self.ch.insert(
                    f"`{MIN_OPT_TABLE}`",
                    [[ts, m["strike"], m["option_type"], m["expiry_str"], o, h, l, c]],
                    column_names=MIN_OPT_COLS,
                )
            except Exception as e:
                print(f"  ⚠️  CH 1m options: {e}")

        try:
            self._min_opts_w.writerow({
                "time_date": ts.strftime("%Y-%m-%d %H:%M:%S"),
                "strike": m["strike"],
                "right": m["option_type"],
                "expiry_date": m["expiry_str"],
                "open": o,
                "high": h,
                "low": l,
                "close": c,
            })
            self._min_opts_f.flush()
        except Exception as e:
            print(f"  ⚠️  CSV 1m options: {e}")


async def _wait_for_first_spot_tick(ws, expect_symbol: str, seconds: float) -> Optional[Dict]:
    end_at = asyncio.get_running_loop().time() + seconds
    debug_left = 10
    echo_count = 0
    while asyncio.get_running_loop().time() < end_at:
        remaining = end_at - asyncio.get_running_loop().time()
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=min(5.0, max(0.1, remaining)))
        except asyncio.TimeoutError:
            print("...waiting for tick")
            continue

        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue

        mt = data.get("MessageType", "")
        iid = (data.get("InstrumentIdentifier", "") or "").strip()
        if mt == "Echo":
            echo_count += 1
            if echo_count <= 3 or echo_count % 10 == 0:
                print(f"  recv: Echo x{echo_count}")
            try:
                await ws.send(json.dumps({"MessageType": "Echo"}))
            except Exception:
                pass
            continue

        if debug_left > 0:
            debug_left -= 1
            ltp_dbg = data.get("LastTradePrice", None)
            print(f"  recv: {mt}  iid={iid}  ltp={ltp_dbg}")

        if mt == "RealtimeResult" and iid.upper() == expect_symbol.upper():
            return data

    return None


async def _wait_for_first_market_message(ws, seconds: float) -> Optional[Dict]:
    end_at = asyncio.get_running_loop().time() + seconds
    echo_count = 0
    while asyncio.get_running_loop().time() < end_at:
        remaining = end_at - asyncio.get_running_loop().time()
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=min(5.0, max(0.1, remaining)))
        except asyncio.TimeoutError:
            print("...waiting for market data")
            continue

        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue

        mt = data.get("MessageType", "")
        if mt == "Echo":
            echo_count += 1
            if echo_count <= 3 or echo_count % 10 == 0:
                print(f"  recv: Echo x{echo_count}")
            try:
                await ws.send(json.dumps({"MessageType": "Echo"}))
            except Exception:
                pass
            continue

        iid = (data.get("InstrumentIdentifier", "") or "").strip()
        print(f"  recv: {mt}  iid={iid}")
        return data

    return None


async def detect_spot_ltp(ws) -> Tuple[Optional[float], Optional[str], Optional[str]]:
    if not SPOT_ENABLED:
        return None, None, None

    def pick_identifier(instruments: Optional[List[Dict]], fallback: str) -> str:
        if instruments:
            ident = (instruments[0].get("Identifier", "") or "").strip()
            if ident:
                return ident
        return fallback.strip()

    candidates = [
        ("NSE_IDX", "NIFTY"),
        ("NSE_IDX", "NIFTY 50"),
        ("NSE_IDX", "NIFTY50"),
        ("NFO", "NIFTY"),
        ("NFO", "NIFTY 50"),
        ("NFO", "NIFTY50"),
    ]

    for exch, sym in candidates:
        print(f"Trying spot: {exch}/{sym}")
        insts = await get_instruments_for(ws, exch, sym)
        ident = pick_identifier(insts, sym)
        if ident != sym:
            print(f"  using identifier: {ident}")

        await sub_realtime(ws, exch, ident)
        await sub_snapshot(ws, exch, ident)
        tick = await _wait_for_first_spot_tick(ws, ident, seconds=15.0)
        if tick:
            ltp = float(tick.get("LastTradePrice", 0) or 0)
            if ltp > 0:
                return ltp, exch, ident
        await sub_realtime(ws, exch, ident, unsub=True)
        await sub_snapshot(ws, exch, ident, unsub=True)

    return None, None, None


async def run():
    probe_mode = "--probe" in sys.argv

    print("=" * 60)
    print("GDFL — NIFTY  (1-sec ticks  +  1-min OHLC)")
    print(f"  Spot    : {SPOT_SYMBOL} ({SPOT_EXCHANGE})")
    print(f"  Options : {OPT_PRODUCT} spot ± {STRIKE_RADIUS} pts ({OPT_EXCHANGE})")
    print(f"  1-sec → {SEC_SPOT_TABLE} / {SEC_OPT_TABLE}")
    print(f"  1-min → {MIN_SPOT_TABLE} / {MIN_OPT_TABLE}")
    print("=" * 60)

    ch = init_clickhouse()

    use_wss = USE_WSS
    ws = await make_ws(use_wss)
    if not await authenticate(ws):
        print("✗ Authentication failed")
        return

    if probe_mode:
        await probe_access(ws, "WS" if not use_wss else "WSS")
        if not use_wss and WSS_URL:
            try:
                await ws.close()
            except Exception:
                pass
            ws = await make_ws(True)
            if await authenticate(ws):
                await probe_access(ws, "WSS")
            try:
                await ws.close()
            except Exception:
                pass
        return

    print("\nFetching NIFTY instruments...")
    instruments = await get_instruments(ws)

    spot_ltp, chosen_spot_exch, chosen_spot_sym = await detect_spot_ltp(ws)
    include_spot = bool(spot_ltp and chosen_spot_exch and chosen_spot_sym)

    spot_exchange = chosen_spot_exch if include_spot else None
    spot_symbol = chosen_spot_sym if include_spot else None

    if include_spot:
        print(f"  ✓ Spot detected: {spot_exchange}/{spot_symbol} LTP={spot_ltp:.2f}")
        strike_min = round((spot_ltp - STRIKE_RADIUS) / STRIKE_STEP) * STRIKE_STEP
        strike_max = round((spot_ltp + STRIKE_RADIUS) / STRIKE_STEP) * STRIKE_STEP
        print(f"  Strike range: {strike_min:.0f} – {strike_max:.0f}  (spot ± {STRIKE_RADIUS})")
    else:
        expiry = get_target_expiry(instruments)
        if expiry:
            strike_min, strike_max = _compute_strike_window_from_chain(instruments, expiry)
            if strike_min and strike_max:
                print(f"  ⚠️  Spot not available; using chain-mid strike window {strike_min:.0f}–{strike_max:.0f}")
            else:
                strike_min, strike_max = 0.0, float("inf")
                print("  ⚠️  Spot not available; subscribing limited options without strike window")
        else:
            strike_min, strike_max = 0.0, float("inf")
            print("  ⚠️  Spot + expiry not available; subscribing limited options only")

    opt_ids, opt_meta = filter_options(instruments, strike_min, strike_max, include_spot=include_spot)

    opt_subs = [(OPT_EXCHANGE, s) for s in opt_ids]
    all_subs = ([(spot_exchange, spot_symbol)] if include_spot else []) + opt_subs
    spot_count = 1 if include_spot else 0
    print(f"\nTotal symbols : {len(all_subs)}  ({spot_count} spot + {len(opt_ids)} options)")
    print(f"Subscriptions : {len(all_subs) * 2} total  ({len(all_subs)} realtime + {len(all_subs)} snapshot)")

    print("\nSubscribing SubscribeRealtime (1-sec) for options...")
    for exch, sym in opt_subs:
        await sub_realtime(ws, exch, sym)
        await asyncio.sleep(0.02)

    print("Subscribing SubscribeSnapshot MINUTE (1-min)...")
    for exch, sym in all_subs:
        await sub_snapshot(ws, exch, sym)
        await asyncio.sleep(0.02)

    print("✓ All subscriptions sent\n")

    first_msg = await _wait_for_first_market_message(ws, seconds=15.0)
    if not first_msg:
        if not use_wss and WSS_URL:
            print("⚠️  No market data on WS. Switching to WSS and retrying...")
            try:
                await ws.close()
            except Exception:
                pass
            use_wss = True
            ws = await make_ws(use_wss)
            if not await authenticate(ws):
                print("✗ Authentication failed on WSS")
                return
            for exch, sym in opt_subs:
                await sub_realtime(ws, exch, sym)
                await asyncio.sleep(0.02)
            for exch, sym in all_subs:
                await sub_snapshot(ws, exch, sym)
                await asyncio.sleep(0.02)
            first_msg = await _wait_for_first_market_message(ws, seconds=15.0)

    if not first_msg:
        print("⚠️  Still no market data (only Echo/timeouts).")

    handler = NiftyHandler(opt_meta, ch, spot_symbol)

    print("=" * 60)
    print("Streaming  1-sec ticks + 1-min bars — Ctrl+C to stop")
    print("=" * 60 + "\n")

    try:
        while True:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    continue

                if data.get("MessageType") == "Echo":
                    try:
                        await ws.send(json.dumps({"MessageType": "Echo"}))
                    except Exception:
                        pass
                    continue

                handler.handle(raw)
            except asyncio.TimeoutError:
                continue
            except websockets.exceptions.ConnectionClosed:
                print("\n⚠️  Disconnected — reconnecting in 5s...")
                await asyncio.sleep(5)
                ws = await make_ws(use_wss)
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
