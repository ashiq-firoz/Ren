"""Day Trader market data for NSE (leading underscore → not a tool module): 5-minute session bars, live quotes, the
NIFTY 50 universe and tagged headlines.

- Bars: Yahoo Finance's chart API, 60 days of 5-minute bars (75 a session, 09:15-15:30 IST). Only finished bars count:
  a bar is used once its five minutes are over, and bars off the 5-minute grid (the live tick) are dropped.
- Live quotes: Yahoo's spark endpoint, 20 symbols a request; each quote carries Yahoo's own timestamp, which is
  reported with every simulated fill so a stale quote is visible.
- Universe: NSE's published NIFTY 50 constituents (cached a day).
- News: Google News' India edition RSS (Yahoo has no Indian headlines). Headlines are tagged by keyword rules only —
  no sentiment, no model reading — and reported with their time and source.
- Trading days: an NSE holiday is a weekday on which NIFTY 50 prints no 5-minute bars by 09:30, so no calendar is
  hard-coded.

Adapted (copied and changed, never imported) from day-trader-skill (MIT License, Copyright (c) 2026 Jake
Schincariol): the bar rules (completed, on-grid bars only) from trader-scanner/scan.py and
trader-timemachine/timemachine.py, and the headline keyword tags from trader-news/news.py (re-worded for Indian
markets: results, order wins, block deals, SEBI, promoters).
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from app.tools.base import ToolError
from app.tools.builtin import _fin_data as D
from app.tools.builtin import _http as H

IST = ZoneInfo("Asia/Kolkata")
SESSION_OPEN = time(9, 15)
SESSION_CLOSE = time(15, 30)
BAR_MIN = 5
SESSION_BARS = 75  # 09:15 → 15:30 in 5-minute bars
MIN_SESSION_BARS = 70  # a past session joins the Time Machine's pool with at most 5 missing bars (filled flat)
NIFTY50_URL = "https://nsearchives.nseindia.com/content/indices/ind_nifty50list.csv"
NEWS_URL = "https://news.google.com/rss/search?q={q}&hl=en-IN&gl=IN&ceid=IN:en"
SPARK_MAX = 20
QUOTE_TTL = 15  # seconds a live quote is reused
NEWS_TTL = 15 * 60
INDEX = "^NSEI"

# Headline tags (trader-news's keyword rules, worded for Indian markets). Tags say what a headline is about; they
# do not say whether it is good or bad.
NEWS_TAGS = [
    ("results", r"\bresults?\b|\bQ[1-4]\b|\bearnings\b|\bprofit\b|\bPAT\b|\brevenue\b|\bEBITDA\b|\bguidance\b"),
    ("order_win", r"\border(s)? (?:win|worth|from|of)\b|\bbags?\b|\bwins? (?:order|contract)\b|\bcontract\b"),
    ("deal", r"\bacqui(?:re|res|red|sition)\b|\bmerger\b|\bstake\b|\bbuyout\b|\btakeover\b|\bdeal\b|\bJV\b"),
    ("block_deal", r"\bblock deal\b|\bbulk deal\b|\bOFS\b|\boffer for sale\b"),
    ("analyst", r"\bupgrade[sd]?\b|\bdowngrade[sd]?\b|\btarget price\b|\bbuy rating\b|\bsell rating\b|\boutperform\b"),
    ("capital", r"\bdividend\b|\bbuyback\b|\bbonus\b|\bstock split\b|\bsplit\b|\brights issue\b|\bQIP\b|\bIPO\b"),
    ("promoter", r"\bpromoter\b|\bpledge\b"),
    ("people", r"\bCEO\b|\bCFO\b|\bMD\b|\bresign|\bsteps down\b|\bappoint"),
    ("regulatory", r"\bSEBI\b|\bRBI\b|\bCCI\b|\bNCLT\b|\bgovt\b|\bgovernment\b|\bpolicy\b|\bapproval\b|\blicen[cs]e\b"),
    ("legal", r"\bprobe\b|\braid\b|\binvestigation\b|\bcourt\b|\bpenalty\b|\bfine[sd]?\b|\bnotice\b|\bfraud\b"),
    ("risk", r"\bdefault\b|\bdowngrade\b|\binsolvency\b|\bbankrupt|\bdelist|\bfire\b|\boutage\b|\bhack|\bbreach\b"),
    ("halt", r"\bhalt(?:s|ed)?\b|\bsuspen(?:d|ded|sion)\b|\bcircuit\b"),
    ("macro", r"\bRBI policy\b|\brepo rate\b|\binflation\b|\bCPI\b|\bGDP\b|\bbudget\b|\bFII\b|\bFPI\b|\btariffs?\b"),
]


def now_ist() -> datetime:
    return D.utc_now().astimezone(IST)


def at(d: date, t: time) -> datetime:
    return datetime.combine(d, t, IST)


def slot_time(slot: int) -> time:
    """The start time of bar `slot` (0 = 09:15)."""
    m = 9 * 60 + 15 + slot * BAR_MIN
    return time(m // 60, m % 60)


def slot_close(slot: int) -> str:
    """'HH:MM' when bar `slot` finishes."""
    m = 9 * 60 + 15 + (slot + 1) * BAR_MIN
    return f"{m // 60:02d}:{m % 60:02d}"


def slot_of(t: time) -> int:
    """Index of the last bar that has finished by clock time t (-1 before the first one)."""
    m = t.hour * 60 + t.minute - (9 * 60 + 15)
    return min(SESSION_BARS - 1, m // BAR_MIN - 1) if m >= BAR_MIN else -1


@dataclass
class Bar:
    slot: int
    o: float
    h: float
    l: float
    c: float
    v: float


@dataclass
class Intraday:
    symbol: str
    name: str | None
    currency: str
    sessions: dict[str, list[Bar]]  # ISO date → bars in slot order (finished bars only)
    price: float | None  # Yahoo's last price
    price_time: datetime | None
    prev_close: float | None

    def days(self) -> list[str]:
        return sorted(self.sessions)

    def full_days(self, before: str) -> list[tuple[str, list[Bar]]]:
        """Usable past sessions strictly before `before`, the Time Machine's pool: at least MIN_SESSION_BARS of the 75
        bars including the first (Yahoo's NSE series usually lacks one to three bars a day), each missing bar filled
        flat at the previous close: a bar with no trade."""
        out = []
        for d, bars in sorted(self.sessions.items()):
            if d >= before or len(bars) < MIN_SESSION_BARS or bars[0].slot != 0:
                continue
            by = {b.slot: b for b in bars}
            filled = []
            for slot in range(SESSION_BARS):
                b = by.get(slot)
                if b is None:
                    c = filled[-1].c
                    b = Bar(slot, c, c, c, c, 0.0)
                filled.append(b)
            out.append((d, filled))
        return out

    def today(self, day: str) -> list[Bar]:
        return self.sessions.get(day, [])


async def _cached(kind: str, key: str, ttl: float, fetch) -> str:
    async with D._lock(f"{kind}:{key}"):
        text = D.cache_get(kind, key, ttl)
        if text is None:
            text = await fetch()
            D.cache_put(kind, key, text)
        return text


def _session_open(now: datetime) -> bool:
    return now.weekday() < 5 and SESSION_OPEN <= now.timetz().replace(tzinfo=None) < SESSION_CLOSE


async def intraday(symbol: str) -> Intraday:
    """60 days of finished 5-minute bars for an NSE symbol (or ^NSEI), refreshed every minute while NSE trades."""
    inst = D.resolve_symbol(symbol)
    sym = inst.symbol
    now = now_ist()
    ttl = 55 if _session_open(now) else 15 * 60

    async def fetch() -> str:
        status, text = await D.yahoo_get(f"/v8/finance/chart/{quote(sym, safe='')}?range=60d&interval=5m")
        if status in (400, 404):
            raise ToolError(f"Yahoo has no intraday bars for {sym}. {D.SEARCH_HINT}")
        D.chart_result(text, sym)
        return text

    return parse_intraday(await _cached("i5m", sym, ttl, fetch), sym, now)


def parse_intraday(text: str, symbol: str, now: datetime) -> Intraday:
    res = D.chart_result(text, symbol)
    meta = res.get("meta") or {}
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0] or {}
    cols = [q.get(k) or [] for k in ("open", "high", "low", "close", "volume")]
    sessions: dict[str, dict[int, Bar]] = {}
    now_ts = now.timestamp()
    for i, ts in enumerate(res.get("timestamp") or []):
        o, h, l, c, v = [col[i] if i < len(col) else None for col in cols]
        if ts is None or None in (o, h, l, c) or int(ts) % (BAR_MIN * 60):
            continue
        if int(ts) + BAR_MIN * 60 > now_ts:  # not finished yet
            continue
        local = datetime.fromtimestamp(int(ts), IST)
        m = local.hour * 60 + local.minute - (9 * 60 + 15)
        if m < 0 or m >= SESSION_BARS * BAR_MIN:
            continue
        sessions.setdefault(local.date().isoformat(), {})[m // BAR_MIN] = Bar(
            m // BAR_MIN, float(o), float(max(h, o, c)), float(min(l, o, c)), float(c), float(v or 0))
    rmt = meta.get("regularMarketTime")
    return Intraday(symbol=symbol, name=meta.get("longName") or meta.get("shortName"),
                    currency=str(meta.get("currency") or "INR"),
                    sessions={d: [b[k] for k in sorted(b)] for d, b in sessions.items()},
                    price=meta.get("regularMarketPrice"),
                    price_time=datetime.fromtimestamp(int(rmt), IST) if rmt else None,
                    prev_close=meta.get("chartPreviousClose") or meta.get("previousClose"))


async def quotes(symbols: list[str]) -> dict[str, dict[str, Any]]:
    """Live quotes: {symbol: {price, time (IST ISO), prev_close}} from Yahoo's spark, 20 symbols a request."""
    syms = list(dict.fromkeys(D.resolve_symbol(s).symbol for s in symbols))
    out: dict[str, dict[str, Any]] = {}
    for i in range(0, len(syms), SPARK_MAX):
        batch = syms[i:i + SPARK_MAX]
        key = ",".join(batch)

        async def fetch(key=key) -> str:
            status, text = await D.yahoo_get(f"/v7/finance/spark?symbols={quote(key, safe=',')}&range=1d&interval=1m")
            if status != 200:
                raise ToolError(f"Yahoo returned HTTP {status} for live quotes")
            return text

        try:
            text = await _cached("quote", key, QUOTE_TTL, fetch)
            rows = (json.loads(text).get("spark") or {}).get("result") or []
        except (ToolError, ValueError):
            continue
        for r in rows:
            meta = ((r.get("response") or [{}])[0] or {}).get("meta") or {}
            price, ts = meta.get("regularMarketPrice"), meta.get("regularMarketTime")
            if r.get("symbol") and price:
                out[r["symbol"]] = {"price": float(price),
                                    "time": datetime.fromtimestamp(int(ts), IST).isoformat() if ts else None,
                                    "prev_close": meta.get("chartPreviousClose") or meta.get("previousClose")}
    return out


async def nifty50() -> list[str]:
    async def fetch() -> str:
        resp = await H.api("GET", NIFTY50_URL, service="NSE", headers={"User-Agent": D.UA}, raw=True, retries=1,
                           timeout=30)
        if "Symbol" not in resp.text[:300]:
            raise ToolError("NSE returned something that is not the NIFTY 50 list")
        return resp.text

    text = await _cached("nse", "nifty50", D.NSE_TTL, fetch)
    rows = csv.DictReader(io.StringIO(text))
    return [f"{r['Symbol'].strip()}.NS" for r in rows if (r.get("Symbol") or "").strip()]


async def trading_day(day: date, now: datetime) -> bool | None:
    """True when NSE trades on `day`, False on a weekend or a holiday (no NIFTY bars by 09:30), None before 09:30."""
    if day.weekday() >= 5:
        return False
    if now < at(day, time(9, 30)):
        return None
    try:
        idx = await intraday(INDEX)
    except ToolError:
        return None
    return bool(idx.today(day.isoformat()))


def tag_headline(title: str) -> list[str]:
    return [label for label, rx in NEWS_TAGS if re.search(rx, title, re.IGNORECASE)]


def news_query(symbol: str, name: str | None) -> str:
    base = name or symbol.split(".")[0]
    base = re.sub(r"\b(limited|ltd\.?|industries)\b", "", base, flags=re.IGNORECASE).strip() or base
    return f"{base} share"


async def headlines(symbol: str, name: str | None, hours: int = 36, limit: int = 8) -> list[dict[str, Any]]:
    """Recent headlines about a stock (Google News, India edition), newest first, each tagged by keyword rules."""
    q = news_query(symbol, name)

    async def fetch() -> str:
        resp = await H.api("GET", NEWS_URL.format(q=quote(q)), service="Google News", headers={"User-Agent": D.UA},
                           raw=True, retries=1, timeout=20)
        return resp.text

    try:
        text = await _cached("news", symbol, NEWS_TTL, fetch)
        root = ET.fromstring(text)
    except (ToolError, ET.ParseError):
        return []
    cutoff = D.utc_now() - timedelta(hours=hours)
    out = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        try:
            when = parsedate_to_datetime(it.findtext("pubDate") or "")
        except (TypeError, ValueError):
            when = None
        if not title or (when is not None and when < cutoff):
            continue
        src = it.find("source")
        source = src.text if src is not None else None
        if source and title.endswith(f" - {source}"):
            title = title[: -len(source) - 3]
        out.append({"title": title, "source": source, "time": when.astimezone(IST).isoformat() if when else None,
                    "link": it.findtext("link"), "tags": tag_headline(title)})
    out.sort(key=lambda x: x["time"] or "", reverse=True)
    return out[:limit]


async def company_names(symbols: list[str]) -> dict[str, str]:
    """NSE's company names for .NS symbols (from the equity list `_fin_data` already caches)."""
    rows = await D.nse_list("equity")
    names = {f"{r.get('SYMBOL', '').strip()}.NS": r.get("NAME OF COMPANY", "").strip() for r in rows}
    return {s: names[s] for s in symbols if s in names}


async def gather_intraday(symbols: list[str], limit: int = 4) -> dict[str, Intraday]:
    """Intraday bars for many symbols; a symbol that fails is left out (and named by the caller)."""
    async def one(s: str):
        try:
            return s, await intraday(s)
        except ToolError:
            return s, None

    out = await H.gather_limited([one(s) for s in symbols], limit=limit)
    await asyncio.sleep(0)
    return {s: d for s, d in out if d is not None}
