"""Fund Manager facts: daily prices, company statements, FX, markets and point-in-time rules (leading underscore →
not a tool module).

Sources, all free and keyless except SEC's required User-Agent:
- Prices: Yahoo Finance's chart API, daily bars over 10 years, split- and dividend-adjusted. Unofficial: it can lag
  or change. One request per symbol, cached on disk for a few hours.
- Statements, US filers: SEC EDGAR XBRL company facts, served as filed by the analysis date (restatements at the
  vintage current then). Needs a User-Agent naming a person and an email (SEC_USER_AGENT or the sec_edgar connector).
- Statements otherwise (Indian listings, or US without a User-Agent): Yahoo's fundamentals time series, which dates
  a quarter by its period end. A historical run only sees a quarter once its legal filing deadline has passed
  (India: SEBI LODR Regulation 33, 45 days after a quarter, 60 after the March year-end; US: 90 days, the slowest
  10-K deadline), so nothing the market could not yet have known leaks in.

Markets: United States (no suffix, benchmark SPY, USD), India NSE (".NS", NIFTY 50 ^NSEI, INR) and BSE (".BO",
SENSEX ^BSESN, INR). Other exchanges are refused rather than guessed at.

Adapted (copied and changed, never imported) from day-trader-skill (MIT License, Copyright (c) 2026 Jake
Schincariol): the Yahoo chart request with its query2 → query1 fallback and the rule that only finished bars count
(trader-timemachine/timemachine.py); the SEC XBRL quarterly builder: latest filing wins, fourth quarter derived as
the year minus three quarters, revenue concept fallbacks, margins, year-on-year growth, TTM
(trader-analyst/facts.py). And from TradingAgents (Apache License 2.0, Copyright Tauric Research): the
point-in-time clamp of every requested date to the analysis date (dataflows/date_window.py), statements filtered to
those filed by that date (dataflows/vendors/sec_edgar.py) and the benchmark chosen by exchange suffix
(memory/settlement.py).
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import re
import time
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import numpy as np

from app.tools.base import ToolError
from app.tools.builtin import _http as H

UA = "Mozilla/5.0 (compatible; RenFundManager/1.0)"
YAHOO_HOSTS = ("query2", "query1")
CHART_YEARS = 10
PRICE_TTL = 6 * 3600  # seconds a cached chart is reused for a run dated today
SEC_TTL = 24 * 3600  # a filing history only changes when something new is filed
FUND_TTL = 24 * 3600
SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"


# ============================================================================ markets and symbols
@dataclass(frozen=True)
class Market:
    code: str
    name: str
    suffix: str
    currency: str
    benchmark: str
    benchmark_name: str
    tz: str


MARKETS = {
    "US": Market("US", "United States (NYSE / Nasdaq)", "", "USD", "SPY", "SPDR S&P 500 ETF (SPY)",
                 "America/New_York"),
    "NSE": Market("NSE", "India, National Stock Exchange", ".NS", "INR", "^NSEI", "NIFTY 50", "Asia/Kolkata"),
    "BSE": Market("BSE", "India, BSE", ".BO", "INR", "^BSESN", "S&P BSE SENSEX", "Asia/Kolkata"),
}
INDIAN_INDICES = {"^NSEI", "^NSEBANK", "^CNXIT", "^NSMIDCP", "^CNX100", "^CNX200", "^CNX500", "^CNXAUTO",
                  "^CNXPHARMA", "^CNXFMCG", "^CNXMETAL", "^CNXREALTY", "^CNXENERGY", "^CNXPSUBANK", "^CNXFIN",
                  "^CNXSC", "^INDIAVIX"}
BSE_INDICES = {"^BSESN", "^BSESMLCAP", "^BSEMDCP", "^BSE100", "^BSE500"}
ALIASES = {"NIFTY": "^NSEI", "NIFTY50": "^NSEI", "NIFTY 50": "^NSEI", "BANKNIFTY": "^NSEBANK",
           "NIFTYBANK": "^NSEBANK", "NIFTY BANK": "^NSEBANK", "SENSEX": "^BSESN", "S&P500": "^GSPC", "SP500": "^GSPC",
           "SPX": "^GSPC",
           # reference series (prices, risk and the Time Machine; never holdings)
           "USDINR": "INR=X", "USD/INR": "INR=X", "USD-INR": "INR=X", "USDINR=X": "INR=X", "INRUSD": "INR=X",
           "XAUUSD": "GC=F", "GOLD FUTURES": "GC=F", "GOLD SPOT": "GC=F", "XAGUSD": "SI=F", "SILVER FUTURES": "SI=F",
           "WTI": "CL=F", "CRUDE OIL": "CL=F", "BRENT": "BZ=F"}
_RAW_SYMBOL = re.compile(r"^[A-Z0-9^][A-Z0-9.\-&^:=/ ]{0,30}$")
_US_PREFIXES = ("NYSE:", "NASDAQ:", "NYSEARCA:", "AMEX:", "NYSEAMERICAN:", "BATS:")
ONE_LETTER_EXCHANGES = {"L", "F", "T", "V"}
ALIAS_NAMES = {"^NSEI": "NIFTY 50 index", "^NSEBANK": "NIFTY Bank index", "^BSESN": "S&P BSE SENSEX index",
               "^GSPC": "S&P 500 index", "INR=X": "USD/INR exchange rate", "GC=F": "Gold futures (COMEX)",
               "SI=F": "Silver futures (COMEX)", "CL=F": "WTI crude oil futures", "BZ=F": "Brent crude oil futures"}
_FX = re.compile(r"^(?:[A-Z]{3}){1,2}=X$")  # INR=X, EURUSD=X
_FUTURE = re.compile(r"^[A-Z0-9]{1,5}=F$")  # GC=F gold, SI=F silver, CL=F crude
SEARCH_HINT = "Look the name up with finance_search (e.g. finance_search('icici gold etf')) instead of guessing."


@dataclass(frozen=True)
class Instrument:
    symbol: str  # Yahoo symbol, e.g. AAPL, BRK-B, RELIANCE.NS, RELIANCE.BO, ^NSEI
    market: Market


def resolve_symbol(raw: str) -> Instrument:
    """Normalise a user's ticker to a Yahoo symbol and its market. Accepts AAPL, BRK.B, NSE:RELIANCE, RELIANCE.NS,
    BSE:RELIANCE, RELIANCE.BO, ^NSEI, the aliases NIFTY, SENSEX, BANKNIFTY, and reference series: FX pairs (INR=X,
    alias USDINR) and futures (GC=F gold, SI=F silver, CL=F crude). A name, not a ticker, belongs in finance_search.
    Refuses other exchanges."""
    s = re.sub(r"\s+", " ", str(raw or "").strip().upper())
    s = ALIASES.get(s, s)
    if not s or not _RAW_SYMBOL.match(s):
        raise ToolError(f"{raw!r} is not a ticker symbol (e.g. AAPL, RELIANCE.NS, GOLDIETF.NS). {SEARCH_HINT}")
    if " " in s and not s.startswith(("NSE:", "BSE:")) and ":" not in s:
        raise ToolError(f"{raw!r} looks like a name, not a ticker. {SEARCH_HINT}")
    s = s.replace(" ", "")
    s = ALIASES.get(s, s)
    if _FX.match(s) or _FUTURE.match(s):  # currency of the quote decides the market once the chart is read
        return Instrument(s, MARKETS["US"])
    if s.startswith("NSE:"):
        s = s[4:] + ".NS"
    elif s.startswith("BSE:"):
        s = s[4:] + ".BO"
    else:
        for p in _US_PREFIXES:
            if s.startswith(p):
                s = s[len(p):]
                break
    if ":" in s:
        raise ToolError(f"{raw!r}: only US listings and Indian NSE / BSE listings are supported.")
    if s.startswith("^"):
        if s in BSE_INDICES:
            return Instrument(s, MARKETS["BSE"])
        return Instrument(s, MARKETS["NSE"] if s in INDIAN_INDICES else MARKETS["US"])
    if s.endswith(".NS"):
        return Instrument(s, MARKETS["NSE"])
    if s.endswith(".BO"):
        if s[:-3].isdigit():
            raise ToolError(f"{raw!r}: Yahoo lists BSE shares by name, not by scrip code: use e.g. RELIANCE.BO "
                            "(or the NSE listing, RELIANCE.NS).")
        return Instrument(s, MARKETS["BSE"])
    if "." in s:
        stem, _, suf = s.rpartition(".")
        # a US share class: BRK.B → BRK-B (Yahoo's spelling); .L .F .T .V are London, Frankfurt, Tokyo, TSX Venture
        if len(suf) == 1 and suf.isalpha() and stem and suf not in ONE_LETTER_EXCHANGES:
            return Instrument(f"{stem}-{suf}", MARKETS["US"])
        raise ToolError(f"{raw!r}: '.{suf}' is not a supported exchange suffix: Indian tickers end in .NS (NSE) or .BO "
                        f"(BSE), US tickers have none. {SEARCH_HINT}")
    return Instrument(s, MARKETS["US"])


def market_for(code_or_currency: str) -> Market:
    key = str(code_or_currency or "").strip().upper()
    if key in MARKETS:
        return MARKETS[key]
    if key in ("INDIA", "IN"):
        return MARKETS["NSE"]
    for m in MARKETS.values():
        if m.currency == key:
            return m
    raise ToolError(f"unknown market or currency {code_or_currency!r}: use US / USD or NSE / BSE / INR")


# ============================================================================ clock and point-in-time
def utc_now() -> datetime:
    """Indirection so tests can pin the clock."""
    return datetime.now(UTC)


def today_iso() -> str:
    return utc_now().date().isoformat()


def as_of_date(requested: str | None) -> str:
    """The date a run is served as of: the requested date, never later than today (TradingAgents' as_of)."""
    today = today_iso()
    if not requested or str(requested).strip().lower() in ("today", "now", "latest"):
        return today
    try:
        d = date.fromisoformat(str(requested).strip()[:10]).isoformat()
    except ValueError as e:
        raise ToolError(f"as_of must be a date like 2026-10-23, got {requested!r}") from e
    return min(d, today)


def is_historical(as_of: str) -> bool:
    return as_of < today_iso()


# ============================================================================ disk cache
def _cache_dir() -> Path:
    from app.core.config import settings

    d = Path(settings.data_dir) / "cache" / "finance"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _cache_file(kind: str, key: str) -> Path:
    return _cache_dir() / f"{kind}-{re.sub(r'[^A-Za-z0-9_.=-]+', '_', key)}.json"


def cache_get(kind: str, key: str, ttl: float) -> str | None:
    p = _cache_file(kind, key)
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if time.time() - float(doc.get("fetched_at", 0)) > ttl:
        return None
    return doc.get("text")


def cache_put(kind: str, key: str, text: str) -> None:
    p = _cache_file(kind, key)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"fetched_at": time.time(), "text": text}), encoding="utf-8")
    os.replace(tmp, p)


def clear_cache() -> None:
    for p in _cache_dir().glob("*.json"):
        p.unlink(missing_ok=True)


_locks: dict[tuple[int, str], asyncio.Lock] = {}


def _lock(key: str) -> asyncio.Lock:
    k = (id(asyncio.get_running_loop()), key)
    if k not in _locks:
        _locks[k] = asyncio.Lock()
    return _locks[k]


# ============================================================================ Yahoo
async def yahoo_get(path: str) -> tuple[int, str]:
    """GET a Yahoo Finance path, query2 first, then query1 when one is rate limiting or failing."""
    last: Exception | None = None
    for host in YAHOO_HOSTS:
        try:
            resp = await H.api("GET", f"https://{host}.finance.yahoo.com{path}", service="Yahoo Finance",
                               headers={"User-Agent": UA, "Accept": "application/json"}, raw=True,
                               allow_status=(400, 404), retries=1, timeout=30)
        except H.ApiError as e:
            last = e
            if e.status is None or e.status == 429 or e.status >= 500:
                continue
            raise
        return resp.status_code, resp.text
    raise ToolError(f"Yahoo Finance did not answer on either host ({last}). Wait a minute and try again.")


@dataclass
class Prices:
    """Adjusted daily bars of one instrument, oldest first, finished bars only."""

    symbol: str
    name: str | None
    market: Market
    currency: str
    dates: list[str]
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray  # split- and dividend-adjusted
    raw_close: np.ndarray  # as quoted
    volume: np.ndarray
    dropped: dict[str, int] = field(default_factory=dict)
    source: str = "yahoo"
    quote_type: str | None = None  # Yahoo's instrumentType: EQUITY, ETF, INDEX, FUTURE, CURRENCY (NSE ETFs say EQUITY)

    def __len__(self) -> int:
        return len(self.dates)

    def upto(self, as_of: str) -> Prices:
        n = int(np.searchsorted(np.array(self.dates), as_of, side="right"))
        return replace(self, dates=self.dates[:n], open=self.open[:n], high=self.high[:n], low=self.low[:n],
                       close=self.close[:n], raw_close=self.raw_close[:n], volume=self.volume[:n])

    def last(self, n: int) -> Prices:
        return replace(self, dates=self.dates[-n:], open=self.open[-n:], high=self.high[-n:], low=self.low[-n:],
                       close=self.close[-n:], raw_close=self.raw_close[-n:], volume=self.volume[-n:])

    def ohlc_ratios(self) -> np.ndarray:
        """(days-1) x 4: each day's open, high, low, close over the previous close (the Time Machine's pool rows)."""
        prev = self.close[:-1]
        return np.column_stack([self.open[1:] / prev, self.high[1:] / prev, self.low[1:] / prev,
                                self.close[1:] / prev])

    def returns(self) -> np.ndarray:
        return self.close[1:] / self.close[:-1] - 1.0


def chart_result(text: str, symbol: str) -> dict:
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ToolError(f"Yahoo returned something that is not JSON for {symbol}") from e
    chart = data.get("chart") if isinstance(data, dict) else None
    if not isinstance(chart, dict):
        raise ToolError(f"Yahoo returned something unexpected for {symbol}")
    res = chart.get("result")
    if not res:
        err = chart.get("error") or {}
        raise ToolError(f"Yahoo has no data for {symbol}: {err.get('description') or 'unknown ticker'}. "
                        f"{SEARCH_HINT}")
    return res[0]


def parse_chart(text: str, inst: Instrument, now: datetime) -> Prices:
    """Yahoo chart JSON → Prices. Dropped: bars with a missing price, duplicate days, and today's bar while the
    session is still trading (its close is not a close yet). Dates are the exchange's own calendar days."""
    res = chart_result(text, inst.symbol)
    meta = res.get("meta") or {}
    tz = ZoneInfo(meta.get("exchangeTimezoneName") or inst.market.tz)
    stamps = res.get("timestamp") or []
    ind = res.get("indicators") or {}
    q = (ind.get("quote") or [{}])[0] or {}
    adj = ((ind.get("adjclose") or [{}])[0] or {}).get("adjclose") or []
    cols = [q.get(k) or [] for k in ("open", "high", "low", "close", "volume")]
    regular = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
    now_ts = now.timestamp()
    dropped = {"no_price": 0, "not_finished": 0, "duplicate_day": 0}
    rows: dict[str, tuple] = {}
    for i, ts in enumerate(stamps):
        o, h, l, c, v = [col[i] if i < len(col) else None for col in cols]
        if ts is None or None in (o, h, l, c) or not c or c <= 0:
            dropped["no_price"] += 1
            continue
        ts = int(ts)
        if ts > now_ts or (regular.get("start") and ts >= int(regular["start"]) and regular.get("end")
                           and now_ts < int(regular["end"])):
            dropped["not_finished"] += 1
            continue
        a = adj[i] if i < len(adj) and adj[i] else c
        f = a / c
        day = datetime.fromtimestamp(ts, tz).date().isoformat()
        if day in rows:
            dropped["duplicate_day"] += 1
        rows[day] = (o * f, max(h, o, c) * f, min(l, o, c) * f, a, c, v or 0)
    days = sorted(rows)
    arr = np.array([rows[d] for d in days], dtype=float).reshape(-1, 6)
    currency = str(meta.get("currency") or inst.market.currency).upper()
    market = inst.market
    if currency != market.currency:
        alt = [m for m in MARKETS.values() if m.currency == currency]
        if not alt:
            raise ToolError(f"{inst.symbol} is quoted in {currency}; only USD (US) and INR (India) instruments "
                            "are supported.")
        market = alt[0]
    return Prices(symbol=inst.symbol, name=meta.get("longName") or meta.get("shortName"), market=market,
                  currency=currency, dates=days, open=arr[:, 0], high=arr[:, 1], low=arr[:, 2], close=arr[:, 3],
                  raw_close=arr[:, 4], volume=arr[:, 5], dropped=dropped,
                  quote_type=str(meta.get("instrumentType") or "").upper() or None)


async def chart_text(symbol: str) -> tuple[str, str]:
    """(chart JSON, source) for a Yahoo symbol: the disk cache if fresh, else one request."""
    async with _lock("chart:" + symbol):
        cached = cache_get("chart", symbol, PRICE_TTL)
        if cached is not None:
            return cached, "cache"
        # An explicit window, not range=10y: Yahoo answers a range a symbol does not list in its validRanges (BSE
        # listings offer only up to 6mo, ytd and max) with the latest quote alone.
        p2 = int(utc_now().timestamp())
        p1 = p2 - CHART_YEARS * 366 * 86400
        status, text = await yahoo_get(f"/v8/finance/chart/{quote(symbol, safe='')}?period1={p1}&period2={p2}"
                                       "&interval=1d")
        if status in (400, 404):
            raise ToolError(f"Yahoo has no chart for {symbol} (HTTP {status}): no such ticker. {SEARCH_HINT}")
        chart_result(text, symbol)  # refuse to cache an error document
        cache_put("chart", symbol, text)
        return text, "yahoo"


async def load_prices(symbol: str | Instrument, as_of: str, *, min_days: int = 2) -> Prices:
    """Adjusted daily bars of `symbol` up to and including `as_of` (finished bars only)."""
    inst = symbol if isinstance(symbol, Instrument) else resolve_symbol(symbol)
    text, source = await chart_text(inst.symbol)
    p = parse_chart(text, inst, utc_now()).upto(as_of)
    p.source = source
    if len(p) < min_days:
        hint = ""
        if inst.market.code == "BSE" and not inst.symbol.startswith("^"):
            hint = (f" Yahoo's daily history for BSE listings is often short; the NSE listing "
                    f"{inst.symbol[:-3]}.NS usually has years of it.")
        raise ToolError(f"only {len(p)} daily bar(s) of {inst.symbol} on or before {as_of}; need {min_days}.{hint}")
    return p


async def load_many(symbols: list[str | Instrument], as_of: str, *, min_days: int = 2) -> dict[str, Prices]:
    insts = [s if isinstance(s, Instrument) else resolve_symbol(s) for s in symbols]
    out = await H.gather_limited([load_prices(i, as_of, min_days=min_days) for i in insts], limit=4)
    return {inst.symbol: p for inst, p in zip(insts, out)}


async def load_fx(from_ccy: str, to_ccy: str, as_of: str) -> Prices | None:
    """Daily rate converting from_ccy into to_ccy (None when they are the same). Only USD and INR."""
    a, b = from_ccy.upper(), to_ccy.upper()
    if a == b:
        return None
    if {a, b} != {"USD", "INR"}:
        raise ToolError(f"no FX conversion from {a} to {b}: only USD and INR are supported")
    text, source = await chart_text("INR=X")  # INR per USD
    usd = MARKETS["US"]
    p = parse_chart(text, Instrument("INR=X", usd), utc_now())
    p = replace(p, market=usd, currency="INR").upto(as_of)  # the quote is in INR; keep the US calendar label
    if a == "INR":  # INR → USD is the reciprocal
        p = replace(p, open=1.0 / p.open, high=1.0 / p.low, low=1.0 / p.high, close=1.0 / p.close,
                    raw_close=1.0 / p.raw_close, currency="USD")
    p.source = source
    return p


def convert(p: Prices, fx: Prices | None, base_currency: str) -> Prices:
    """Prices in the fund's base currency: each bar times that day's rate (inner join on dates)."""
    if fx is None:
        return p
    common = sorted(set(p.dates) & set(fx.dates))
    ia = {d: i for i, d in enumerate(p.dates)}
    ib = {d: i for i, d in enumerate(fx.dates)}
    a = np.array([ia[d] for d in common], dtype=int)
    r = fx.close[np.array([ib[d] for d in common], dtype=int)]
    return replace(p, dates=common, open=p.open[a] * r, high=p.high[a] * r, low=p.low[a] * r,
                   close=p.close[a] * r, raw_close=p.raw_close[a] * r, volume=p.volume[a],
                   currency=base_currency.upper())


def align(series: dict[str, Prices]) -> tuple[list[str], dict[str, Prices]]:
    """Restrict every series to the days all of them traded (an inner join). A holiday in one market folds that
    day's move into the next common close, so no return is lost."""
    common = sorted(set.intersection(*(set(p.dates) for p in series.values())))
    out = {}
    for k, p in series.items():
        idx = {d: i for i, d in enumerate(p.dates)}
        a = np.array([idx[d] for d in common], dtype=int)
        out[k] = replace(p, dates=common, open=p.open[a], high=p.high[a], low=p.low[a], close=p.close[a],
                         raw_close=p.raw_close[a], volume=p.volume[a])
    return common, out


# ============================================================================ finding instruments by name
# Yahoo's search finds companies (HDFC Bank → HDFCBANK.NS) but not Indian ETFs ("icici gold etf" returns US funds),
# and Yahoo labels NSE ETFs EQUITY. NSE publishes every listed ETF and equity as a CSV, so those lists are the
# directory for India; Yahoo's search adds US listings, FX pairs and futures.
NSE_LISTS = {"etf": "https://nsearchives.nseindia.com/content/equities/eq_etfseclist.csv",
             "equity": "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"}
NSE_TTL = 24 * 3600
# Issuer codes at the start of NSE ETF security names (ICICIPRAMC - ..., MIRAEAMC-..., NIPINDETF...), longest first.
ETF_ISSUERS = [("ICICI", "ICICI Prudential"), ("MIRAE", "Mirae Asset"), ("MOTILAL", "Motilal Oswal"),
               ("DSP", "DSP"), ("GROWW", "Groww"), ("KOTAK", "Kotak Mahindra"), ("HDFC", "HDFC"),
               ("EDEL", "Edelweiss"), ("NIPPON", "Nippon India"), ("NIP", "Nippon India"), ("RELCAP", "Nippon India"),
               ("SBI", "SBI"), ("BIRLA", "Aditya Birla Sun Life"), ("ABSL", "Aditya Birla Sun Life"), ("UTI", "UTI"),
               ("AXIS", "Axis"), ("ZERODHA", "Zerodha"), ("AONE", "Angel One"), ("LIC", "LIC"), ("TATA", "Tata"),
               ("BFAM", "Bajaj Finserv"), ("BANDHAN", "Bandhan"), ("QUANTUM", "Quantum"), ("QUANT", "Quant"),
               ("INVESCO", "Invesco"), ("BARODA", "Baroda BNP Paribas"), ("SHRIRAM", "Shriram"), ("UNION", "Union"),
               ("HSBC", "HSBC"), ("JIOBLA", "Jio BlackRock"), ("CHOICE", "Choice")]
# Yahoo search exchange codes this group can price: US venues, NSE, BSE, FX and the US futures exchanges.
YAHOO_EXCHANGES = {"NMS": "US", "NGM": "US", "NCM": "US", "NYQ": "US", "PCX": "US", "ASE": "US", "BTS": "US",
                   "NAS": "US", "NYS": "US", "NSI": "NSE", "BSE": "BSE", "CCY": "FX", "CMX": "Futures",
                   "NYM": "Futures", "CBT": "Futures", "CME": "Futures", "NYB": "Futures"}
TYPE_WORDS = {"etf": "ETF", "etfs": "ETF", "bees": "ETF", "fund": "ETF", "stock": "EQUITY", "stocks": "EQUITY",
              "share": "EQUITY", "shares": "EQUITY", "ltd": "EQUITY", "limited": "EQUITY", "company": "EQUITY",
              "future": "FUTURE", "futures": "FUTURE", "fx": "CURRENCY", "forex": "CURRENCY", "currency": "CURRENCY",
              "index": "INDEX"}
FILLER = {"the", "of", "and", "a", "an", "about", "tell", "me", "price", "status", "for", "on", "in", "what", "is",
          "nse", "bse", "india", "indian"}


def words(text: str) -> list[str]:
    """Lower-case words of a name, splitting CamelCase and runs of capitals (ICICIPrudGoldETF → icici prud gold etf)."""
    parts = re.findall(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+", str(text or ""))
    return [p.lower() for p in parts if p]


async def nse_list(kind: str) -> list[dict[str, str]]:
    """NSE's published list of ETFs or equities (cached a day). Empty when NSE cannot be reached."""
    import csv
    import io

    async with _lock("nse:" + kind):
        text = cache_get("nse", kind, NSE_TTL)
        if text is None:
            try:
                resp = await H.api("GET", NSE_LISTS[kind], service="NSE", headers={"User-Agent": UA}, raw=True,
                                   retries=1, timeout=30)
            except ToolError:
                return []
            text = resp.text
            if "Symbol" not in text[:200] and "SYMBOL" not in text[:200]:
                return []
            cache_put("nse", kind, text)
    return [{k.strip(): (v or "").strip() for k, v in row.items() if k} for row in csv.DictReader(io.StringIO(text))]


def etf_issuer(security_name: str, symbol: str) -> str | None:
    key = re.sub(r"[^A-Z]", "", security_name.upper())
    for code, name in ETF_ISSUERS:
        if key.startswith(code):
            return name
    if symbol.endswith("IETF"):
        return "ICICI Prudential"
    if symbol.endswith("BEES"):
        return "Nippon India"
    return None


def etf_row(r: dict[str, str]) -> dict[str, Any]:
    sym = r.get("Symbol", "")
    underlying = r.get("Underlying Asset", "")
    issuer = etf_issuer(r.get("SecurityName", ""), sym)
    name = underlying if "etf" in underlying.lower() else " ".join(x for x in (issuer, underlying, "ETF") if x)
    return {"symbol": f"{sym}.NS", "name": name, "type": "ETF", "market": "NSE", "issuer": issuer,
            "underlying": underlying, "asset_class": (r.get("ETF Underlying") or "").title() or None,
            "listed": r.get("DateofListing"), "isin": r.get("ISINNumber"), "source": "NSE ETF list",
            "_words": set(words(sym) + [sym.lower()] + words(r.get("SecurityName", "")) + words(underlying)
                          + words(r.get("ETF Underlying", "")) + words(r.get("Underlying Key", ""))
                          + words(issuer or "") + ["etf"])}


def equity_row(r: dict[str, str]) -> dict[str, Any]:
    sym = r.get("SYMBOL", "")
    name = r.get("NAME OF COMPANY", "")
    return {"symbol": f"{sym}.NS", "name": name, "type": "EQUITY", "market": "NSE", "listed": r.get("DATE OF LISTING"),
            "isin": r.get("ISIN NUMBER"), "source": "NSE equity list",
            "_words": set(words(sym) + [sym.lower()] + words(name))}


async def nse_directory() -> list[dict[str, Any]]:
    etfs, equities = await asyncio.gather(nse_list("etf"), nse_list("equity"))
    return [etf_row(r) for r in etfs if r.get("Symbol")] + [equity_row(r) for r in equities if r.get("SYMBOL")]


async def nse_etf(symbol: str) -> dict[str, Any] | None:
    """The NSE ETF list's row for a .NS / .BO symbol, or None when it is not an NSE-listed ETF."""
    stem = symbol.rsplit(".", 1)[0].upper()
    if not symbol.upper().endswith((".NS", ".BO")):
        return None
    for r in await nse_list("etf"):
        if r.get("Symbol", "").upper() == stem:
            row = etf_row(r)
            row.pop("_words")
            row["symbol"] = symbol.upper()
            return row
    return None


def match_score(query: list[str], doc: set[str], idf: dict[str, float], max_idf: float) -> float:
    """How well a name's words cover the query's, each query word weighted by its rarity (IDF): an exact word scores
    1, a prefix either way 0.85 (icic ↔ icici), a close misspelling 0.7 x similarity, otherwise 0."""
    from difflib import SequenceMatcher

    total = got = 0.0
    for q in query:
        weight = idf.get(q, max_idf)
        best = 0.0
        if q in doc:
            best = 1.0
        else:
            for w in doc:
                if len(q) >= 3 and len(w) >= 3 and (w.startswith(q) or (q.startswith(w) and len(q) - len(w) <= 2)):
                    best = max(best, 0.85)
                elif w[:1] == q[:1] and abs(len(w) - len(q)) <= 2:
                    r = SequenceMatcher(None, q, w).ratio()
                    if r >= 0.8:
                        best = max(best, 0.7 * r)
            if best and q not in idf:
                weight = min((idf.get(w, max_idf) for w in doc if w.startswith(q) or q.startswith(w)), default=weight)
        total += weight
        got += weight * best
    return got / total if total else 0.0


async def yahoo_search(query: str) -> list[dict[str, Any]]:
    """Yahoo's symbol search, keeping only listings this group can price."""
    try:
        status, text = await yahoo_get(f"/v1/finance/search?q={quote(query)}&quotesCount=15&newsCount=0"
                                       "&listsCount=0&enableFuzzyQuery=true")
        quotes = json.loads(text).get("quotes") or [] if status == 200 else []
    except (ToolError, ValueError):
        return []
    out = []
    for rank, x in enumerate(quotes):
        venue = YAHOO_EXCHANGES.get(str(x.get("exchange") or ""))
        qt = str(x.get("quoteType") or "").upper()
        if not venue or qt in ("MUTUALFUND", "OPTION", "CRYPTOCURRENCY") or not x.get("symbol"):
            continue
        try:  # only what the other tools accept (drops contract months such as MGCG27.CMX)
            resolve_symbol(x["symbol"])
        except ToolError:
            continue
        name = x.get("longname") or x.get("shortname") or x["symbol"]
        out.append({"symbol": x["symbol"], "name": name, "type": qt or None, "market": venue,
                    "source": "Yahoo search", "_rank": rank, "_words": set(words(name) + [x["symbol"].lower()])})
    return out


GENERIC_NAME_WORDS = {"limited", "ltd", "inc", "corp", "corporation", "company", "co", "plc", "the", "of", "and",
                      "etf", "fund", "index", "trust", "shares", "class"}


def name_coverage(query: list[str], name: str) -> float:
    """Share of a name's distinctive words the query covers: 'Tata Motors Limited' beats 'Tata Motors Passenger
    Vehicles Limited' for 'tata motors'."""
    ws = [w for w in words(name) if w not in GENERIC_NAME_WORDS] or words(name)
    if not ws:
        return 0.0
    hit = sum(1 for w in ws if any(w == q or (len(q) >= 3 and (w.startswith(q) or q.startswith(w))) for q in query))
    return hit / len(ws)


async def search_instruments(query: str, limit: int = 10, kind: str | None = None) -> dict[str, Any]:
    """Instruments matching a name, ranked: NSE's lists for India plus Yahoo's search for US listings, FX and
    futures. A result is 'confident' at a score of 0.75 or more."""
    toks = [t for t in words(query) if t not in FILLER]
    hint = kind or next((TYPE_WORDS[t] for t in toks if t in TYPE_WORDS), None)
    q = [t for t in toks if t not in TYPE_WORDS] or toks
    if not q:
        raise ToolError("give a name to search for, e.g. 'icici gold etf' or 'tata motors'")
    nse, yahoo = await asyncio.gather(nse_directory(), yahoo_search(query))
    docs = nse + yahoo
    alias = ALIASES.get(re.sub(r"\s+", " ", query.strip().upper()))
    if alias:  # 'gold futures', 'usdinr', 'sensex': the alias table answers even when Yahoo's search does not
        kind_of = "INDEX" if alias.startswith("^") else "CURRENCY" if _FX.match(alias) else (
            "FUTURE" if _FUTURE.match(alias) else None)
        docs.append({"symbol": alias, "name": ALIAS_NAMES.get(alias, alias), "type": kind_of,
                     "market": resolve_symbol(alias).market.code, "source": "alias",
                     "_words": set(words(ALIAS_NAMES.get(alias, alias)) + toks)})
    n = max(1, len(docs))
    df: dict[str, int] = {}
    for d in docs:
        for w in d["_words"]:
            df[w] = df.get(w, 0) + 1
    idf = {w: math.log(n / (1 + c)) + 1.0 for w, c in df.items()}
    max_idf = math.log(n) + 1.0
    glued = "".join(toks)  # 'nifty bees' → niftybees, 'hdfc bank' → hdfcbank: the ticker itself
    seen: dict[str, dict[str, Any]] = {}
    for d in docs:
        if hint and d.get("type") and d["type"] != hint and not (hint == "EQUITY" and d["type"] == "ETF"):
            continue
        s = match_score(q, d["_words"], idf, max_idf)
        stem = d["symbol"].split(".")[0].split("=")[0].lower()
        exact = stem in (glued, *toks) or d["symbol"] == alias
        if exact:
            s = max(s, 1.0)
        if s < 0.5:
            continue
        row = {k: v for k, v in d.items() if not k.startswith("_") and v not in (None, "")}
        row.update(score=round(s, 3), _exact=exact, _cover=name_coverage(q, d.get("name", "")),
                   _src=d["source"] != "Yahoo search", _rank=d.get("_rank", 99))
        prev = seen.get(row["symbol"])
        if prev is None or (s, row["_src"]) > (prev["score"], prev["_src"]):
            seen[row["symbol"]] = {**(prev or {}), **row}
    ranked = sorted(seen.values(), key=lambda r: (-r["score"], not r["_exact"], -r["_cover"], not r["_src"],
                                                  r["_rank"], len(r.get("name", "")), r["symbol"]))
    total = len(ranked)
    ranked = [{k: v for k, v in r.items() if not k.startswith("_")} for r in ranked[:limit]]
    for r in ranked:
        r["confident"] = r["score"] >= 0.75
    out: dict[str, Any] = {"query": query, "type_hint": hint, "results": ranked, "matches": total,
                           "sources": {"nse_listings": len(nse), "yahoo_results": len(yahoo)}}
    if total > len(ranked):
        out["more"] = (f"{total - len(ranked)} more match; narrow the query (issuer + underlying, e.g. 'icici nifty "
                       "bank etf') or raise limit")
    if not nse:
        out["note"] = "NSE's lists could not be reached, so Indian ETFs may be missing; Yahoo's search was used alone."
    if not ranked:
        out["note"] = (out.get("note", "") + " No listing matched. Try the issuer and the underlying, e.g. "
                       "'nippon gold', 'icici nifty 50 etf', or a company name.").strip()
    elif not ranked[0]["confident"]:
        out["note"] = "No confident match: show the user these candidates and ask which one they mean."
    return out


async def instrument_profile(symbol: str | Instrument, prices: Prices | None = None) -> dict[str, Any]:
    """What an instrument is: ETF (with NSE's underlying, issuer, listing date, ISIN for NSE ETFs), equity, index,
    FX pair or future. NSE ETFs are told apart through NSE's list, since Yahoo calls them EQUITY."""
    inst = symbol if isinstance(symbol, Instrument) else resolve_symbol(symbol)
    if inst.symbol.startswith("^"):
        return {"symbol": inst.symbol, "type": "INDEX"}
    if _FX.match(inst.symbol):
        return {"symbol": inst.symbol, "type": "CURRENCY"}
    if _FUTURE.match(inst.symbol):
        return {"symbol": inst.symbol, "type": "FUTURE"}
    etf = await nse_etf(inst.symbol)
    if etf:
        return etf
    qt = prices.quote_type if prices is not None else None
    if qt is None:
        try:
            qt = parse_chart((await chart_text(inst.symbol))[0], inst, utc_now()).quote_type
        except ToolError:
            qt = None
    return {"symbol": inst.symbol, "type": qt or "EQUITY"}


NOT_HOLDINGS = {"INDEX": "an index", "CURRENCY": "an FX rate", "FUTURE": "a futures contract"}


# ============================================================================ fundamentals: SEC EDGAR (US)
CONCEPTS = {
    "revenue": ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues",
                "RevenuesNetOfInterestExpense", "RevenueFromContractWithCustomerIncludingAssessedTax",
                "SalesRevenueNet", "SalesRevenueGoodsNet", "SalesRevenueServicesNet"],
    "cost_of_revenue": ["CostOfGoodsAndServicesSold", "CostOfRevenue", "CostOfGoodsSold"],
    "gross_profit": ["GrossProfit"],
    "operating_income": ["OperatingIncomeLoss"],
    "net_income": ["NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic"],
    "eps_diluted": ["EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted"],
}


async def sec_user_agent(ctx) -> str | None:
    """SEC wants a User-Agent naming a person and an email: SEC_USER_AGENT (environment or backend/.env), or the
    workspace's sec_edgar connector."""
    from app.core.config import settings

    ua = (os.environ.get("SEC_USER_AGENT") or settings.sec_user_agent or "").strip()
    if ua:
        return ua
    if ctx is not None:
        try:
            ua = str((await ctx.connector("sec_edgar")).get("user_agent") or "").strip()
        except ToolError:
            ua = ""
    return ua or None


async def sec_json(url: str, ua: str, key: str) -> Any:
    async with _lock("sec:" + key):
        cached = cache_get("sec", key, SEC_TTL)
        if cached is None:
            resp = await H.api("GET", url, service="SEC EDGAR", headers={"User-Agent": ua}, raw=True,
                               allow_status=(404,), retries=2, timeout=60)
            if resp.status_code == 404:
                raise ToolError(f"SEC has no data at {url} (no XBRL filings for this company?)")
            cached = resp.text
            cache_put("sec", key, cached)
    return json.loads(cached)


def _d(s: str) -> date:
    return date.fromisoformat(s)


def facts_for(companyfacts: dict, concept: str, unit_hint: str, as_of: str) -> list[dict]:
    """Raw facts for one us-gaap concept, only those filed on or before as_of (what was public then)."""
    node = companyfacts.get("facts", {}).get("us-gaap", {}).get(concept)
    if not node:
        return []
    units = node.get("units", {})
    unit = unit_hint if unit_hint in units else next(iter(units), None)
    return [f for f in units.get(unit, []) if str(f.get("filed", "")) <= as_of] if unit else []


def periods(facts: list[dict]) -> dict:
    """{(start, end): fact} for duration facts from 10-Q/10-K/20-F/40-F; the latest filing wins (restatements),
    the fiscal label comes from the first filing that reported the period."""
    latest: dict = {}
    first: dict = {}
    for f in facts:
        if "start" not in f or f.get("form", "").split("/")[0] not in ("10-Q", "10-K", "20-F", "40-F"):
            continue
        key = (f["start"], f["end"])
        stamp = (f.get("filed", ""), f.get("accn", ""))
        if key not in latest or stamp > (latest[key].get("filed", ""), latest[key].get("accn", "")):
            latest[key] = f
        if key not in first or stamp < (first[key].get("filed", ""), first[key].get("accn", "")):
            first[key] = f
    out = {}
    for key, f in latest.items():
        g = dict(f)
        g["fy"], g["fp"] = first[key].get("fy"), first[key].get("fp")
        out[key] = g
    return out


def quarterly(facts: list[dict]) -> dict:
    """{end: {...}} three-month values; a missing fourth quarter is the year minus its three quarters (derived)."""
    q: dict = {}
    years = []
    for (start, end), f in periods(facts).items():
        days = (_d(end) - _d(start)).days
        if 80 <= days <= 100:
            q[end] = {"value": f["val"], "start": start, "end": end, "derived": False, "fy": f.get("fy"),
                      "fp": f.get("fp"), "form": f.get("form"), "filed": f.get("filed")}
        elif 350 <= days <= 380:
            years.append((start, end, f))
    for start, end, f in years:
        if end in q:
            continue
        inside = sorted((v for v in q.values() if v["start"] >= start and v["end"] < end), key=lambda v: v["end"])
        if len(inside) != 3:
            continue
        q[end] = {"value": f["val"] - sum(v["value"] for v in inside),
                  "start": (_d(inside[-1]["end"]) + timedelta(days=1)).isoformat(), "end": end, "derived": True,
                  "fy": f.get("fy"), "fp": "Q4", "form": f.get("form"), "filed": f.get("filed")}
    return q


def _series_sec(companyfacts: dict, key: str, as_of: str) -> dict:
    unit = "USD/shares" if key == "eps_diluted" else "USD"
    merged: dict = {}
    for concept in CONCEPTS[key]:
        for end, v in quarterly(facts_for(companyfacts, concept, unit, as_of)).items():
            merged.setdefault(end, dict(v, concept=concept))
    return merged


def _yoy_match(series: dict, end: str, days: int = 365, slack: int = 10) -> dict | None:
    target = _d(end) - timedelta(days=days)
    best = None
    for e in series:
        gap = abs((_d(e) - target).days)
        if gap <= slack and (best is None or gap < best[0]):
            best = (gap, e)
    return series[best[1]] if best else None


def _growth(a: float | None, b: float | None) -> float | None:
    if a is None or b in (None, 0):
        return None
    return round(100.0 * (a - b) / abs(b), 1)


def _margin(part: float | None, whole: float | None) -> float | None:
    if part is None or not whole:
        return None
    return round(100.0 * part / whole, 1)


def statement_rows(s: dict[str, dict], quarters: int) -> tuple[list[dict], dict]:
    """Quarter rows (newest first) with margins and year-on-year growth, plus TTM sums, from per-metric series
    {metric: {end: {"value", ...}}}."""
    rev = s.get("revenue", {})
    ni = s.get("net_income", {})
    ends = sorted(set(rev) | set(ni), reverse=True)[:quarters]
    rows = []
    for end in ends:
        r = rev.get(end, {}).get("value")
        gp = s.get("gross_profit", {}).get(end, {}).get("value")
        if gp is None and r is not None and end in s.get("cost_of_revenue", {}):
            gp = r - s["cost_of_revenue"][end]["value"]
        oi = s.get("operating_income", {}).get(end, {}).get("value")
        n = ni.get(end, {}).get("value")
        eps = s.get("eps_diluted", {}).get(end, {}).get("value")
        prior = {k: _yoy_match(s.get(k, {}), end) for k in ("revenue", "net_income", "eps_diluted")}
        base = rev.get(end) or ni.get(end) or {}
        rows.append({
            "period_end": end, "fiscal": " ".join(str(x) for x in (base.get("fp"), base.get("fy")) if x) or None,
            "derived_q4": bool(base.get("derived")), "revenue": r, "gross_profit": gp, "operating_income": oi,
            "net_income": n, "eps_diluted": round(eps, 2) if eps is not None else None,
            "gross_margin_pct": _margin(gp, r), "operating_margin_pct": _margin(oi, r), "net_margin_pct": _margin(n, r),
            "revenue_yoy_pct": _growth(r, (prior["revenue"] or {}).get("value")),
            "net_income_yoy_pct": _growth(n, (prior["net_income"] or {}).get("value")),
            "eps_yoy_pct": _growth(eps, (prior["eps_diluted"] or {}).get("value")),
            "filed": base.get("filed"), "form": base.get("form"),
        })
    ttm = {}
    for key in ("revenue", "net_income", "eps_diluted"):
        last4 = sorted(s.get(key, {}))[-4:]
        if len(last4) == 4 and (_d(last4[-1]) - _d(last4[0])).days < 300:
            ttm[key] = sum(s[key][e]["value"] for e in last4)
    if "eps_diluted" in ttm:
        ttm["eps_diluted"] = round(ttm["eps_diluted"], 2)
    return rows, ttm


async def sec_cik(ua: str, ticker: str) -> tuple[str, str]:
    tickers = await sec_json(SEC_TICKERS_URL, ua, "company_tickers")
    want = {ticker.upper(), ticker.upper().replace("-", "."), ticker.upper().replace(".", "-")}
    for row in tickers.values():
        if str(row.get("ticker", "")).upper() in want:
            return str(row["cik_str"]).zfill(10), row.get("title") or ticker
    raise ToolError(f"{ticker} is not in SEC's ticker list (not a US SEC filer?)")


async def sec_fundamentals(ua: str, ticker: str, as_of: str, quarters: int) -> dict:
    cik, title = await sec_cik(ua, ticker)
    facts = await sec_json(SEC_FACTS_URL.format(cik=cik), ua, f"facts-{cik}")
    s = {k: _series_sec(facts, k, as_of) for k in CONCEPTS}
    if not s["revenue"] and not s["net_income"]:
        raise ToolError(f"no quarterly revenue or net income filed by {as_of} in {ticker}'s XBRL facts")
    rows, ttm = statement_rows(s, quarters)
    return {"entity": facts.get("entityName") or title, "cik": cik, "source": "SEC EDGAR XBRL company facts",
            "point_in_time": f"only figures filed on or before {as_of} (restatements at the vintage current then)",
            "currency": "USD", "quarters": rows, "ttm": ttm}


async def sec_last_earnings(ua: str, ticker: str, as_of: str) -> str | None:
    """Filing date of the newest earnings 8-K (item 2.02) filed on or before as_of."""
    cik, _ = await sec_cik(ua, ticker)
    sub = await sec_json(SEC_SUBMISSIONS_URL.format(cik=cik), ua, f"submissions-{cik}")
    rec = sub.get("filings", {}).get("recent", {})
    items = rec.get("items") or []
    for i, form in enumerate(rec.get("form", [])):
        filed = rec["filingDate"][i]
        if form == "8-K" and filed <= as_of and "2.02" in ((items[i] if i < len(items) else "") or ""):
            return filed
    return None


# ============================================================================ fundamentals: Yahoo time series
YF_TYPES = {"revenue": "TotalRevenue", "gross_profit": "GrossProfit", "operating_income": "OperatingIncome",
            "net_income": "NetIncome", "eps_diluted": "DilutedEPS"}


def disclosure_lag_days(market: Market, period_end: str) -> int:
    """Days after a quarter's end by which its results must be public. India (SEBI LODR Reg. 33): 45, or 60 for
    the March quarter (annual audited results). US fallback: 90, the slowest 10-K deadline (conservative)."""
    if market.currency == "INR":
        return 60 if _d(period_end).month == 3 else 45
    return 90


async def yahoo_fundamentals(inst: Instrument, as_of: str, quarters: int) -> dict:
    key = f"{inst.symbol}-quarterly"
    async with _lock("fund:" + key):
        text = cache_get("fund", key, FUND_TTL)
        if text is None:
            p2 = int(utc_now().timestamp())
            p1 = p2 - 6 * 366 * 86400
            types = ",".join("quarterly" + t for t in YF_TYPES.values())
            status, text = await yahoo_get(f"/ws/fundamentals-timeseries/v1/finance/timeseries/"
                                           f"{quote(inst.symbol, safe='')}?type={types}&period1={p1}&period2={p2}")
            if status != 200:
                raise ToolError(f"Yahoo has no statements for {inst.symbol} (HTTP {status})")
            cache_put("fund", key, text)
    try:
        results = json.loads(text)["timeseries"]["result"] or []
    except (ValueError, KeyError, TypeError) as e:
        raise ToolError(f"Yahoo returned unreadable statements for {inst.symbol}") from e
    hist = is_historical(as_of)
    s: dict[str, dict] = {k: {} for k in YF_TYPES}
    currency = None
    withheld = 0
    for r in results:
        t = ((r.get("meta") or {}).get("type") or [""])[0]
        metric = next((k for k, v in YF_TYPES.items() if "quarterly" + v == t), None)
        if not metric:
            continue
        for row in r.get(t) or []:
            if not row or (row.get("periodType") or "3M") != "3M":
                continue
            end = row.get("asOfDate")
            val = (row.get("reportedValue") or {}).get("raw")
            if not end or val is None or end > as_of:
                continue
            if hist and (_d(end) + timedelta(days=disclosure_lag_days(inst.market, end))).isoformat() > as_of:
                withheld += 1
                continue
            currency = currency or row.get("currencyCode")
            s[metric][end] = {"value": float(val), "end": end}
    if not s["revenue"] and not s["net_income"]:
        raise ToolError(f"no quarterly revenue or net income for {inst.symbol} known by {as_of}")
    rows, ttm = statement_rows(s, quarters)
    out = {"entity": None, "source": "Yahoo Finance fundamentals time series (dated by period end)",
           "currency": currency or inst.market.currency, "quarters": rows, "ttm": ttm}
    if hist:
        out["point_in_time"] = (f"historical run: a quarter counts only once its filing deadline has passed by {as_of} "
                                f"({'SEBI LODR Reg. 33: 45 days, 60 for March' if inst.market.currency == 'INR' else '90 days'}); "
                                f"{withheld} later-known data point(s) withheld")
    else:
        out["point_in_time"] = "figures Yahoo shows today; quarters are dated by their period end, not their filing"
    return out


async def fundamentals(ctx, symbol: str, as_of: str, quarters: int = 6) -> dict:
    """Quarterly statements as known on as_of: SEC as filed for US filers (with a User-Agent), else Yahoo. An ETF has
    no statements of its own: an NSE ETF gets its NSE listing profile instead; indices, FX and futures say so."""
    inst = resolve_symbol(symbol)
    prof = await instrument_profile(inst)
    if prof["type"] == "ETF":
        if prof.get("source") == "NSE ETF list":
            return {"symbol": inst.symbol, "market": inst.market.code, "type": "ETF", "etf": prof,
                    "note": "An ETF files no company statements of its own. This is its NSE listing record; for "
                            "performance use finance_prices, finance_risk and finance_time_machine."}
        raise ToolError(f"{inst.symbol} is an ETF: it has no company statements. Use finance_prices, finance_risk and "
                        "finance_time_machine for it.")
    if prof["type"] in NOT_HOLDINGS:
        raise ToolError(f"{inst.symbol} is {NOT_HOLDINGS[prof['type']]}: it has no company statements. Use "
                        "finance_prices, finance_risk and finance_time_machine for it.")
    if inst.market.code == "US":
        ua = await sec_user_agent(ctx)
        if ua:
            return {"symbol": inst.symbol, "market": inst.market.code, **await sec_fundamentals(
                ua, inst.symbol, as_of, quarters)}
        out = await yahoo_fundamentals(inst, as_of, quarters)
        out["note"] = ("SEC EDGAR (statements as filed) needs a User-Agent with a name and email: set SEC_USER_AGENT "
                       "or connect 'SEC EDGAR' in Connectors. Served from Yahoo instead.")
        return {"symbol": inst.symbol, "market": inst.market.code, **out}
    return {"symbol": inst.symbol, "market": inst.market.code, **await yahoo_fundamentals(inst, as_of, quarters)}


# ============================================================================ results calendar (event risk)
def _quarter_ends_around(d: date) -> list[date]:
    out = []
    for y in (d.year - 1, d.year, d.year + 1):
        for m, last in ((3, 31), (6, 30), (9, 30), (12, 31)):
            out.append(date(y, m, last))
    return out


def india_results_window(as_of: str, horizon_days: int, published_ends: set[str]) -> dict:
    """Whether quarterly results can land inside the horizon, from SEBI's deadlines (fiscal quarters ending
    Jun / Sep / Dec / Mar, as for nearly all Indian listed companies). A quarter counts as pending when its results
    are not in the statements data yet; that data can lag a release by days, so 'deadline' means the legal deadline
    falls inside the horizon, not that the release certainly does. Stale data cannot tell, so it says unknown."""
    start = _d(as_of)
    end = start + timedelta(days=math.ceil(horizon_days * 7 / 5) + 1)
    rule = "SEBI LODR Regulation 33: results within 45 days of a quarter's end, 60 days for the March year-end"
    newest = max(published_ends, default=None)
    if newest is None or _d(newest) < start - timedelta(days=200):
        return {"flag": None, "rule": rule, "horizon_end": end.isoformat(),
                "note": f"unknown: the statements data stops at {newest or 'nothing'}, so it cannot show which results "
                        "are already out"}
    due = []
    for q in _quarter_ends_around(start):
        if q.isoformat() <= newest or q >= end:
            continue
        deadline = q + timedelta(days=60 if q.month == 3 else 45)
        if deadline < start:
            continue
        due.append({"quarter_end": q.isoformat(), "due_by": deadline.isoformat(),
                    "within_horizon": "deadline" if q < start and deadline <= end else "possible"})
    return {"flag": bool(due), "rule": rule, "horizon_end": end.isoformat(), "pending": due[:2],
            "note": "pending = not in the statements data yet (which can lag a release by days)"}


def us_results_window(as_of: str, horizon_days: int, last_release: str | None) -> dict:
    start = _d(as_of)
    end = start + timedelta(days=math.ceil(horizon_days * 7 / 5) + 1)
    if not last_release:
        return {"flag": None, "note": "no earnings release (8-K item 2.02) found on file", "horizon_end": end.isoformat()}
    nxt = _d(last_release) + timedelta(days=91)
    while nxt + timedelta(days=14) < start:
        nxt += timedelta(days=91)
    lo, hi = nxt - timedelta(days=14), nxt + timedelta(days=14)
    return {"flag": bool(lo <= end and hi >= start), "last_release": last_release,
            "estimated_next": nxt.isoformat(), "estimate_window": [lo.isoformat(), hi.isoformat()],
            "rule": "estimated: the last earnings 8-K plus one quarter (91 days), +-14 days",
            "horizon_end": end.isoformat()}


async def results_calendar(ctx, symbol: str, as_of: str, horizon_days: int,
                           statements: dict | None = None) -> dict:
    """Whether a results announcement can fall inside the holding horizon (a WARN for the risk committee)."""
    inst = resolve_symbol(symbol)
    prof = await instrument_profile(inst)
    if prof["type"] != "EQUITY":
        return {"flag": False, "note": f"{prof['type'].lower()}: no company results to announce"}
    try:
        if inst.market.currency == "INR":
            st = statements or await yahoo_fundamentals(inst, as_of, 8)
            return india_results_window(as_of, horizon_days, {r["period_end"] for r in st["quarters"]})
        ua = await sec_user_agent(ctx)
        if not ua:
            return {"flag": None, "note": "unavailable: SEC EDGAR needs SEC_USER_AGENT or the sec_edgar connector"}
        return us_results_window(as_of, horizon_days, await sec_last_earnings(ua, inst.symbol, as_of))
    except ToolError as e:
        return {"flag": None, "note": f"unavailable: {e}"}
