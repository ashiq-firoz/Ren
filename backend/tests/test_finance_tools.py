"""Finance tool group end to end on synthetic markets: Yahoo chart / fundamentals and SEC EDGAR served by an
httpx.MockTransport, the clock pinned, no network. Covers US and Indian (NSE) symbols, FX, point-in-time cut-offs,
the book, rebalancing, the review report, the ledger's settlement, and the Fund Manager's seeding."""
from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import unquote
from zoneinfo import ZoneInfo

import httpx
import numpy as np
import pytest

import app.tools.builtin.finance  # noqa: F401  (registers the group)
from app.tools import net
from app.tools.base import Risk, ToolError, ToolResult, registry
from app.tools.builtin import _fin_data as D
from app.tools.builtin.finance import load_universe
from app.tools.connectors import connector_kinds

NOW = datetime(2026, 10, 23, 22, 0, tzinfo=UTC)  # Friday, after the US and Indian closes
START = date(2021, 6, 1)
US_HOLIDAYS = {"2025-12-25", "2026-01-01", "2026-07-03", "2026-09-07"}
IN_HOLIDAYS = {"2026-01-26", "2026-08-14", "2026-10-02", "2025-10-21"}

MARKET_SPECS = {
    "US": {"currency": "USD", "tz": "America/New_York", "open": (9, 30), "close": (16, 0), "holidays": US_HOLIDAYS,
           "seed": 101},
    "IN": {"currency": "INR", "tz": "Asia/Kolkata", "open": (9, 15), "close": (15, 30), "holidays": IN_HOLIDAYS,
           "seed": 202},
    "FX": {"currency": "INR", "tz": "Europe/London", "open": (7, 0), "close": (21, 0), "holidays": set(), "seed": 303},
    "FUT": {"currency": "USD", "tz": "America/New_York", "open": (9, 0), "close": (17, 0), "holidays": US_HOLIDAYS,
            "seed": 404},
}
# symbol: (market, start price, beta to the market factor, idiosyncratic daily vol, seed)
SYMBOLS = {
    "SPY": ("US", 420.0, 1.0, 0.0, 1), "AAPL": ("US", 150.0, 1.2, 0.012, 2), "MSFT": ("US", 300.0, 1.0, 0.010, 3),
    "^NSEI": ("IN", 17000.0, 1.0, 0.0, 4), "RELIANCE.NS": ("IN", 2400.0, 1.1, 0.011, 5),
    "TCS.NS": ("IN", 3300.0, 0.8, 0.010, 6), "INR=X": ("FX", 74.0, 1.0, 0.0, 7),
    "GOLDIETF.NS": ("IN", 45.0, 0.1, 0.009, 8), "GC=F": ("FUT", 1800.0, 1.0, 0.0, 9),
}
# What Yahoo reports as instrumentType: it calls NSE ETFs EQUITY, so only NSE's list can tell them apart.
YAHOO_TYPES = {"SPY": "ETF", "^NSEI": "INDEX", "INR=X": "CURRENCY", "GC=F": "FUTURE"}
NSE_ETF_CSV = """Symbol,Underlying Asset,SecurityName,DateofListing,MarketLot,ISINNumber,FaceValue,ETF Underlying,Underlying Key
NIFTYBEES,Nifty 50,NIPINDETFNIFTYBEES,08-Jan-02,1,INF204KB14I2,1,EQUITY,Nifty 50
GOLDBEES,Gold,NIPINDETFGOLDBEES,19-Mar-07,1,INF204KB17I5,1,COMMODITY,GOLD
GOLDIETF,Gold,ICICIPrudGoldETF,02-Sep-10,1,INF109KC1NT3,1,COMMODITY,GOLD
NIFTYIETF,Nifty 50,ICICIPruNiftyETF,26-Mar-13,1,INF109K012R6,10,EQUITY,Nifty 50
SILVERIETF,Domestic Price of Silver,ICICIPRAMC-ICICISILVE,31-Jan-22,1,INF109KC1Y56,10,COMMODITY,SILVER
BANKIETF,Nifty Bank,ICICIPRAMC-IPRU5008,15-Jul-19,1,INF109KC15I8,10,EQUITY,Nifty Bank
SETFGOLD,Gold,SBIAMC-SBIGOLD,28-Apr-09,1,INF200KA16D8,1,COMMODITY,GOLD
"""
NSE_EQUITY_CSV = """SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, MARKET LOT, ISIN NUMBER, FACE VALUE
RELIANCE,Reliance Industries Limited,EQ,29-NOV-1995,10,1,INE002A01018,10
TCS,Tata Consultancy Services Limited,EQ,25-AUG-2004,1,1,INE467B01029,1
HDFCBANK,HDFC Bank Limited,EQ,08-NOV-1995,1,1,INE040A01034,1
ICICIBANK,ICICI Bank Limited,EQ,17-SEP-1997,2,1,INE090A01021,2
ICICIGI,ICICI Lombard General Insurance Company Limited,EQ,27-SEP-2017,10,1,INE765G01017,10
"""


def _yahoo_search(q: str) -> dict:
    """Yahoo's search, as it really behaves: companies and US funds, never Indian ETFs."""
    q = q.lower()
    quotes = []
    if "apple" in q:
        quotes.append({"symbol": "AAPL", "quoteType": "EQUITY", "exchange": "NMS", "longname": "Apple Inc."})
    if "gold" in q:
        quotes += [{"symbol": "GC=F", "quoteType": "FUTURE", "exchange": "CMX", "shortname": "Gold Dec 26"},
                   {"symbol": "GLD", "quoteType": "ETF", "exchange": "PCX", "longname": "SPDR Gold Shares"}]
    if "hdfc" in q:
        quotes += [{"symbol": "HDB", "quoteType": "EQUITY", "exchange": "NYQ", "longname": "HDFC Bank Limited"},
                   {"symbol": "HDFA.F", "quoteType": "EQUITY", "exchange": "FRA", "longname": "HDFC Bank Limited"}]
    quotes += [{"symbol": "SPY", "quoteType": "ETF", "exchange": "PCX", "longname": "SPDR S&P 500 ETF Trust"}]
    return {"quotes": quotes, "news": []}


def _days(holidays: set[str]) -> list[date]:
    out, d = [], START
    while d <= NOW.date():
        if d.weekday() < 5 and d.isoformat() not in holidays:
            out.append(d)
        d += timedelta(days=1)
    return out


def _factor(market: str, n: int) -> np.ndarray:
    """A market's daily returns with volatility regimes (calm 0.7 %, stressed 1.8 %, persistent)."""
    rng = np.random.default_rng(MARKET_SPECS[market]["seed"])
    s, vol = 0, []
    for _ in range(n):
        if rng.random() > 0.97:
            s = 1 - s
        vol.append((0.007, 0.018)[s] if market != "FX" else 0.003)
    return rng.normal(0.0004 if market != "FX" else 0.0001, 1.0, n) * np.array(vol)


def _chart(sym: str) -> dict:
    market, p0, beta, idio, seed = SYMBOLS[sym]
    spec = MARKET_SPECS[market]
    days = _days(spec["holidays"])
    f = _factor(market, len(days))
    rng = np.random.default_rng(seed)
    r = beta * f + rng.normal(0, idio, len(days)) if idio else f
    close = p0 * np.cumprod(1 + r)
    opens = np.concatenate([[p0], close[:-1]]) * (1 + rng.normal(0, 0.002, len(days)))
    high = np.maximum(opens, close) * (1 + np.abs(rng.normal(0, 0.006, len(days))))
    low = np.minimum(opens, close) * (1 - np.abs(rng.normal(0, 0.006, len(days))))
    # SPY pays dividends: adjusted closes before 2025 sit 2 % below the quoted ones
    adj = [c * (0.98 if sym == "SPY" and d.year < 2025 else 1.0) for c, d in zip(close, days)]
    tz = ZoneInfo(spec["tz"])

    def stamp(d, hm):
        return int(datetime.combine(d, time(*hm), tz).timestamp())

    meta = {"currency": spec["currency"], "symbol": sym, "exchangeTimezoneName": spec["tz"], "longName": f"{sym} Inc",
            "instrumentType": YAHOO_TYPES.get(sym, "EQUITY"),
            "dataGranularity": "1d", "currentTradingPeriod": {"regular": {"start": stamp(days[-1], spec["open"]),
                                                                          "end": stamp(days[-1], spec["close"])}}}
    return {"chart": {"result": [{
        "meta": meta, "timestamp": [stamp(d, spec["open"]) for d in days],
        "indicators": {"quote": [{"open": opens.round(4).tolist(), "high": high.round(4).tolist(),
                                  "low": low.round(4).tolist(), "close": close.round(4).tolist(),
                                  "volume": [1_000_000] * len(days)}],
                       "adjclose": [{"adjclose": [round(a, 4) for a in adj]}]}}], "error": None}}


CHARTS = {s: _chart(s) for s in SYMBOLS}

YF_QUARTERS = ["2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30"]


def _yahoo_fund(sym: str) -> dict:
    base = 2.0e12 if sym == "RELIANCE.NS" else 6.0e11
    ccy = MARKET_SPECS[SYMBOLS[sym][0]]["currency"]
    out = []
    for key, scale in (("TotalRevenue", 1.0), ("GrossProfit", 0.4), ("OperatingIncome", 0.15),
                       ("NetIncome", 0.08), ("DilutedEPS", 1e-11)):
        rows = [{"asOfDate": q, "periodType": "3M", "currencyCode": ccy,
                 "reportedValue": {"raw": base * scale * (1 + 0.02 * i)}} for i, q in enumerate(YF_QUARTERS)]
        out.append({"meta": {"symbol": [sym], "type": ["quarterly" + key]}, "quarterly" + key: rows})
    return {"timeseries": {"result": out, "error": None}}


SEC_TICKERS = {"0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
               "1": {"cik_str": 789019, "ticker": "MSFT", "title": "Microsoft Corp"}}


def _fact(start, end, val, filed, form="10-Q", fy=2026, fp="Q1", accn="a"):
    return {"start": start, "end": end, "val": val, "filed": filed, "form": form, "fy": fy, "fp": fp, "accn": accn}


AAPL_REVENUE = [
    _fact("2024-09-29", "2024-12-28", 124e9, "2025-01-31", fy=2025, fp="Q1"),
    _fact("2024-12-29", "2025-03-29", 95e9, "2025-05-02", fy=2025, fp="Q2"),
    _fact("2025-03-30", "2025-06-28", 94e9, "2025-08-01", fy=2025, fp="Q3"),
    _fact("2024-09-29", "2025-09-27", 416e9, "2025-10-31", form="10-K", fy=2025, fp="FY"),
    _fact("2025-09-28", "2025-12-27", 130e9, "2026-01-30", fy=2026, fp="Q1"),
    _fact("2025-12-28", "2026-03-28", 100e9, "2026-05-01", fy=2026, fp="Q2", accn="b"),
    _fact("2025-12-28", "2026-03-28", 101e9, "2026-07-31", fy=2026, fp="Q3", accn="c"),  # restated in the next 10-Q
    _fact("2026-03-29", "2026-06-27", 99e9, "2026-07-31", fy=2026, fp="Q3", accn="c"),
]
AAPL_FACTS = {"cik": 320193, "entityName": "Apple Inc.", "facts": {"us-gaap": {
    "Revenues": {"units": {"USD": AAPL_REVENUE}},
    "NetIncomeLoss": {"units": {"USD": [dict(f, val=f["val"] * 0.25) for f in AAPL_REVENUE]}},
}}}
AAPL_SUBMISSIONS = {"filings": {"recent": {
    "form": ["10-Q", "8-K", "8-K", "10-Q"], "filingDate": ["2026-07-31", "2026-07-30", "2026-06-02", "2026-05-01"],
    "items": ["", "2.02,9.01", "5.07", ""], "accessionNumber": ["1", "2", "3", "4"],
    "reportDate": ["2026-06-27", "", "", "2026-03-28"], "primaryDocument": ["a.htm", "b.htm", "c.htm", "d.htm"]}}}


def _handler(request: httpx.Request) -> httpx.Response:
    host, path = request.url.host, unquote(request.url.path)
    if host.endswith("finance.yahoo.com"):
        sym = path.rsplit("/", 1)[1]
        if path.startswith("/v8/finance/chart/"):
            if sym in CHARTS:
                return httpx.Response(200, json=CHARTS[sym])
            return httpx.Response(404, json={"chart": {"result": None, "error": {"description": "No data found"}}})
        if path.startswith("/ws/fundamentals-timeseries/") and sym in SYMBOLS and SYMBOLS[sym][0] in ("US", "IN"):
            return httpx.Response(200, json=_yahoo_fund(sym))
        if path == "/v1/finance/search":
            return httpx.Response(200, json=_yahoo_search(request.url.params.get("q", "")))
    if host == "nsearchives.nseindia.com":
        if path.endswith("eq_etfseclist.csv"):
            return httpx.Response(200, text=NSE_ETF_CSV)
        if path.endswith("EQUITY_L.csv"):
            return httpx.Response(200, text=NSE_EQUITY_CSV)
    if host == "www.sec.gov" and path == "/files/company_tickers.json":
        return httpx.Response(200, json=SEC_TICKERS)
    if host == "data.sec.gov" and path.endswith("CIK0000320193.json"):
        return httpx.Response(200, json=AAPL_FACTS if "companyfacts" in path else AAPL_SUBMISSIONS)
    return httpx.Response(404, text="not found")


@pytest.fixture
def market(monkeypatch):
    calls: list[str] = []

    def handler(request):
        calls.append(str(request.url))
        return _handler(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    monkeypatch.setattr(net, "http", lambda: client)
    monkeypatch.setattr(D, "utc_now", lambda: NOW)
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    D.clear_cache()
    return calls


async def call(ctx, tool, /, **args):
    spec = registry.get(tool)
    assert spec is not None, f"tool {tool} is not registered"
    return await spec.handler(ctx, **spec.validate(args))


def _c(res):
    return res.content if isinstance(res, ToolResult) else res


def _fund() -> str:
    return "t-" + uuid.uuid4().hex[:10]


# ============================================================================ registration
def test_group_registered():
    g = registry.group("finance")
    assert (g.prefix, g.category, g.icon) == ("finance", "data", "trending-up")
    assert {t.name for t in g.tools} == {
        "finance_search", "finance_prices", "finance_fundamentals", "finance_risk", "finance_markov",
        "finance_time_machine",
        "finance_optimize", "finance_book_get", "finance_book_set", "finance_rebalance", "finance_decisions",
        "finance_fund_review"}
    for spec in g.tools:
        assert len(spec.description) > 40
        assert spec.risk in (Risk.LOW, Risk.MEDIUM), spec.name  # nothing here trades or sends anything
        for pname, prop in spec.parameters["properties"].items():
            assert prop.get("description"), f"{spec.name}.{pname}"
    assert registry.get("finance_book_set").scope == "write"
    assert registry.get("finance_fund_review").scope == "write"
    assert registry.get("finance_time_machine").effective_risk({"chart": True}) == Risk.MEDIUM
    assert registry.get("finance_time_machine").effective_risk({}) == Risk.LOW
    assert "sec_edgar" in connector_kinds and g.connector_optional


@pytest.mark.parametrize("raw,symbol,market", [
    ("aapl", "AAPL", "US"), ("BRK.B", "BRK-B", "US"), ("NASDAQ:MSFT", "MSFT", "US"),
    ("NSE:RELIANCE", "RELIANCE.NS", "NSE"), ("reliance.ns", "RELIANCE.NS", "NSE"), ("M&M.NS", "M&M.NS", "NSE"),
    ("BSE:RELIANCE", "RELIANCE.BO", "BSE"), ("NIFTY", "^NSEI", "NSE"), ("sensex", "^BSESN", "BSE"), ("^GSPC", "^GSPC", "US"),
])
def test_resolve_symbol(raw, symbol, market):
    inst = D.resolve_symbol(raw)
    assert (inst.symbol, inst.market.code) == (symbol, market)


@pytest.mark.parametrize("raw", ["VOD.L", "LSE:VOD", "", "DROP TABLE;", "500325.BO", "BSE:500325"])
def test_resolve_symbol_refuses_other_exchanges(raw):
    with pytest.raises(ToolError):
        D.resolve_symbol(raw)


def test_unfinished_bar_is_dropped():
    inst = D.resolve_symbol("AAPL")
    text = json.dumps(CHARTS["AAPL"])
    done = D.parse_chart(text, inst, NOW)
    live = D.parse_chart(text, inst, datetime(2026, 10, 23, 15, 0, tzinfo=UTC))  # 11:00 New York
    assert done.dates[-1] == "2026-10-23" and live.dates[-1] == "2026-10-22"
    assert live.dropped["not_finished"] == 1
    ind = D.parse_chart(json.dumps(CHARTS["RELIANCE.NS"]), D.resolve_symbol("RELIANCE.NS"), NOW)
    assert ind.currency == "INR" and ind.dates[-1] == "2026-10-23" and "2026-10-02" not in ind.dates


# ============================================================================ facts
async def test_prices_us_and_india_with_point_in_time(tool_ctx, market):
    res = await call(tool_ctx, "finance_prices", symbols=["AAPL", "NSE:RELIANCE"], recent_days=3)
    by = {i["symbol"]: i for i in res["instruments"]}
    assert by["AAPL"]["currency"] == "USD" and by["RELIANCE.NS"]["currency"] == "INR"
    assert by["AAPL"]["last_date"] == "2026-10-23" and len(by["AAPL"]["recent_closes"]) == 3
    assert by["AAPL"]["last_close"] == pytest.approx(CHARTS["AAPL"]["chart"]["result"][0]["indicators"]["quote"][0]
                                                     ["close"][-1], abs=1e-3)
    assert by["RELIANCE.NS"]["indicators_adjusted"]["rsi_14"] is not None
    past = await call(tool_ctx, "finance_prices", symbols=["AAPL"], as_of="2026-03-02")
    assert past["instruments"][0]["last_date"] == "2026-03-02"
    future = await call(tool_ctx, "finance_prices", symbols=["SPY"], as_of="2030-01-01")
    assert future["as_of"] == "2026-10-23"  # a date after today is clamped to today
    n = len(market)
    await call(tool_ctx, "finance_prices", symbols=["AAPL"])
    assert len(market) == n  # served from the cache


async def test_unknown_ticker_is_a_plain_error(tool_ctx, market):
    with pytest.raises(ToolError, match="no chart for ZZZZ"):
        await call(tool_ctx, "finance_prices", symbols=["ZZZZ"])


async def test_risk_and_markov(tool_ctx, market):
    res = await call(tool_ctx, "finance_risk", symbols=["AAPL", "MSFT"], years=2)
    a = res["instruments"][0]
    assert a["benchmark"] == "SPY" and 0.5 < a["beta"] < 2.0 and a["max_drawdown"] < 0
    assert a["drawdown_trough"] >= a["drawdown_peak"]
    assert res["correlation"]["AAPL"]["AAPL"] == pytest.approx(1.0)
    ind = await call(tool_ctx, "finance_risk", symbols=["TCS.NS"], years=2)
    assert ind["instruments"][0]["benchmark"] == "^NSEI"
    mk = await call(tool_ctx, "finance_markov", symbol="NIFTY", years=3)
    assert mk["symbol"] == "^NSEI" and mk["current_state"] in mk["state_names"]
    assert mk["tests"]["volatility_memory"]["significant"]  # the synthetic market has real volatility regimes
    assert len(mk["reading"]) == 2 and "spells persist" in mk["reading"][0]


async def test_fundamentals_india_respects_sebi_deadlines(tool_ctx, market):
    now = await call(tool_ctx, "finance_fundamentals", symbol="RELIANCE.NS", quarters=8)
    assert now["quarters"][0]["period_end"] == "2026-06-30" and now["currency"] == "INR"
    assert now["quarters"][0]["revenue_yoy_pct"] == pytest.approx(round(100 * (1.10 / 1.02 - 1), 1), abs=0.1)
    past = await call(tool_ctx, "finance_fundamentals", symbol="RELIANCE.NS", as_of="2026-08-01")
    assert past["quarters"][0]["period_end"] == "2026-03-31"  # June quarter due by Aug 14, so not yet known
    assert "withheld" in past["point_in_time"]


async def test_fundamentals_us_as_filed(tool_ctx, market, monkeypatch):
    fallback = await call(tool_ctx, "finance_fundamentals", symbol="AAPL")
    assert "SEC_USER_AGENT" in fallback["note"]  # no User-Agent: Yahoo instead, and it says so
    monkeypatch.setenv("SEC_USER_AGENT", "Test Runner test@example.com")
    now = await call(tool_ctx, "finance_fundamentals", symbol="AAPL", quarters=8)
    q = {r["period_end"]: r for r in now["quarters"]}
    assert now["source"].startswith("SEC") and "2026-06-27" in q
    assert q["2026-03-28"]["revenue"] == 101e9  # the restatement, as filed by today
    assert q["2025-09-27"]["derived_q4"] and q["2025-09-27"]["revenue"] == 416e9 - 124e9 - 95e9 - 94e9
    then = await call(tool_ctx, "finance_fundamentals", symbol="AAPL", as_of="2026-07-15", quarters=8)
    q2 = {r["period_end"]: r for r in then["quarters"]}
    assert "2026-06-27" not in q2 and q2["2026-03-28"]["revenue"] == 100e9  # the original, before the restatement


async def test_results_calendar(tool_ctx, market, monkeypatch):
    ind = await D.results_calendar(tool_ctx, "RELIANCE.NS", "2026-10-23", 21)
    assert ind["flag"] and ind["pending"][0] == {"quarter_end": "2026-09-30", "due_by": "2026-11-14",
                                                 "within_horizon": "deadline"}
    stale = D.india_results_window("2026-10-23", 21, {"2025-06-30"})
    assert stale["flag"] is None and "unknown" in stale["note"]
    quiet = D.india_results_window("2026-12-20", 5, {"2026-09-30"})  # Sep results out, Dec quarter not ended yet
    assert quiet["flag"] is False
    none = await D.results_calendar(tool_ctx, "AAPL", "2026-10-23", 21)
    assert none["flag"] is None and "unavailable" in none["note"]
    monkeypatch.setenv("SEC_USER_AGENT", "Test Runner test@example.com")
    us = await D.results_calendar(tool_ctx, "AAPL", "2026-10-23", 21)
    assert us["last_release"] == "2026-07-30" and us["estimated_next"] == "2026-10-29" and us["flag"]


# ============================================================================ the Time Machine
async def test_time_machine_single_symbol_is_reproducible(tool_ctx, market):
    args = {"symbol": "RELIANCE.NS", "horizon_days": 10, "replays": 2000, "walk_forward_windows": 12,
            "stop_pct": 0.05, "target_pct": 0.08}
    a = await call(tool_ctx, "finance_time_machine", **args)
    b = await call(tool_ctx, "finance_time_machine", **args)
    c = await call(tool_ctx, "finance_time_machine", **{**args, "seed": 7})
    assert a["outcomes"] == b["outcomes"] and a["outcomes"] != c["outcomes"]
    assert a["benchmark"] == "^NSEI" and a["currency"] == "INR" and a["seed"] == 19
    o = a["outcomes"]
    assert o["p5_return"] <= o["median_return"] <= o["p95_return"] and 0 <= o["p_beat_benchmark"] <= 1
    st = a["stop_target"]
    assert st["p_target"] + st["p_stop"] + st["p_neither"] == pytest.approx(1.0, abs=1e-3)
    assert st["r_at_target"] == pytest.approx(1.6, abs=0.01) and st["verdict"]
    assert a["walk_forward"]["windows"] == 12 and a["rating"] in ("Hold", "REVIEW", "Buy", "Overweight",
                                                                  "Underweight", "Sell")
    assert "bands" not in o and "Not investment advice" in a["note"]


async def test_time_machine_mixed_weights_in_usd(tool_ctx, market):
    res = _c(await call(tool_ctx, "finance_time_machine", weights={"AAPL": 0.5, "RELIANCE.NS": 0.4},
                        horizon_days=21, replays=1500, walk_forward_windows=0, chart=True))
    r = res["result"]
    assert r["benchmark"] == "SPY" and r["currency"] == "USD" and r["cash_weight"] == pytest.approx(0.1)
    assert r["rating"] in ("Hold", "REVIEW")  # no walk-forward record, so no directional call is allowed
    assert res["path"].endswith(".png") and res["path"].startswith("output/fund/")


async def test_universe_converts_rupees_to_dollars(tool_ctx, market):
    U = await load_universe(["RELIANCE.NS"], "SPY", "USD", "2026-10-23", 100)
    loc = U.local["RELIANCE.NS"]
    rate = CHARTS["INR=X"]["chart"]["result"][0]["indicators"]["adjclose"][0]["adjclose"][-1]
    assert U.price_base("RELIANCE.NS") == pytest.approx(loc.raw_close[-1] / rate, rel=1e-6)
    assert U.prices["RELIANCE.NS"].currency == "USD"
    assert not set(U.dates) & (US_HOLIDAYS | IN_HOLIDAYS)  # only days both markets traded


# ============================================================================ the book, rebalancing, the review, the ledger
async def _india_book(ctx, fund):
    return await call(ctx, "finance_book_set", fund=fund, base_currency="INR", cash=500000.0, positions=[
        {"symbol": "NSE:RELIANCE", "quantity": 400, "average_price": 2500.0},
        {"symbol": "TCS.NS", "quantity": 150}], limits={"max_position_pct": 60})


async def test_book_set_and_get(tool_ctx, market):
    fund = _fund()
    empty = await call(tool_ctx, "finance_book_get", fund=fund)
    assert empty["exists"] is False
    saved = await _india_book(tool_ctx, fund)
    assert saved["book"]["benchmark"] == "^NSEI" and saved["saved"] == f"shared/fund/{fund}/book.json"
    got = await call(tool_ctx, "finance_book_get", fund=fund)
    v = got["valuation"]
    px = {s: p["price"] for s, p in v["positions"].items()}
    assert v["nav"] == pytest.approx(500000 + 400 * px["RELIANCE.NS"] + 150 * px["TCS.NS"], abs=0.05)
    assert sum(p["weight"] for p in v["positions"].values()) + v["cash_weight"] == pytest.approx(1.0, abs=1e-3)
    merged = await call(tool_ctx, "finance_book_set", fund=fund, replace_positions=False,
                        positions=[{"symbol": "TCS.NS", "quantity": 0}])
    assert [p["symbol"] for p in merged["book"]["positions"]] == ["RELIANCE.NS"]
    with pytest.raises(ToolError, match="no chart"):
        await call(tool_ctx, "finance_book_set", fund=fund, positions=[{"symbol": "NOPE.NS", "quantity": 1}])
    with pytest.raises(ToolError, match="unknown limit"):
        await call(tool_ctx, "finance_book_set", fund=fund, limits={"max_leverage": 3})


async def test_rebalance_proposes_paper_trades_and_blocks(tool_ctx, market):
    fund = _fund()
    await _india_book(tool_ctx, fund)
    res = await call(tool_ctx, "finance_rebalance", fund=fund, method="inverse_vol", replays=1000, years=2)
    assert res["risk_committee"]["status"] in ("PASS", "BLOCK")
    assert set(res["target_weights"]) == {"RELIANCE.NS", "TCS.NS"}
    assert res["simulated"]["p_beat_benchmark"]["current"] is not None
    assert "Nothing was bought or sold" in res["note"]
    blocked = await call(tool_ctx, "finance_rebalance", fund=fund, target_weights={"TCS.NS": 1.0},
                         replays=500, years=2)
    sells = [t for t in blocked["risk_committee"]["trades"] if t["side"] == "sell"]
    assert sells and all(t["status"] == "PASS" for t in sells)  # selling out of RELIANCE is always allowed
    await call(tool_ctx, "finance_book_set", fund=fund, limits={"blocked": ["TCS.NS"]})
    res2 = await call(tool_ctx, "finance_rebalance", fund=fund, target_weights={"TCS.NS": 0.5, "RELIANCE.NS": 0.5},
                      replays=500, years=2)
    buys = [t for t in res2["risk_committee"]["trades"] if t["symbol"] == "TCS.NS" and t["side"] == "buy"]
    assert buys and buys[0]["status"] == "BLOCK" and "blocked" in buys[0]["reasons"][0]


async def test_fund_review_writes_the_report_and_settles_later(tool_ctx, market):
    fund = _fund()
    await _india_book(tool_ctx, fund)
    res = _c(await call(tool_ctx, "finance_fund_review", fund=fund, replays=1000, years=2, report=True))
    assert res["fund_rating"] in ("Hold", "REVIEW", "Buy", "Overweight", "Underweight", "Sell")
    assert res["benchmark"] == "^NSEI" and res["ledger"]["recorded"] == 3  # the fund and its two holdings
    for key in ("markdown", "docx", "chart"):
        assert tool_ctx.workspace.resolve(res["report"][key], must_exist=True).stat().st_size > 500
    md = tool_ctx.workspace.resolve(res["report"]["markdown"]).read_text(encoding="utf-8")
    assert "Fund rating" in md and "seed 19" in md and "Not investment advice" in md
    rel = next(h for h in res["holdings"] if h["symbol"] == "RELIANCE.NS")
    assert rel["fundamentals"]["period_end"] == "2026-06-30" and rel["events"]["flag"] is True
    again = _c(await call(tool_ctx, "finance_fund_review", fund=fund, replays=1000, years=2, report=False))
    assert again["ledger"]["recorded"] == 0 and again["ledger"]["already_recorded"] == 3
    # a review dated in July has finished its 21-day window by today: the ledger settles it
    await call(tool_ctx, "finance_fund_review", fund=fund, as_of="2026-07-01", replays=500, years=2, report=False,
               include_fundamentals=False)
    led = await call(tool_ctx, "finance_decisions", fund=fund)
    assert led["settlement"]["settled"] == 3 and led["track_record"]["settled"] == 3
    out = [e for e in led["latest"] if e["status"] == "settled"]
    assert out and {"alpha", "beat_benchmark", "brier", "in_band", "entry_date", "exit_date"} <= set(out[0]["outcome"])
    assert out[0]["outcome"]["entry_date"] > out[0]["as_of"]  # entered at the first close after the call


async def test_review_needs_a_book(tool_ctx, market):
    with pytest.raises(ToolError, match="no book"):
        await call(tool_ctx, "finance_fund_review", fund=_fund())


# ============================================================================ the agent
async def test_fund_manager_is_granted_the_finance_tools(db_ready, org_ctx):
    import app.tools.builtin  # noqa: F401
    from app.agents.defaults import FUND_MANAGER
    from app.core.db import session_scope
    from app.tools.builtin import load_builtin_tools
    from app.tools.disclosure import initial_tools
    from app.tools.executor import resolve_tools

    load_builtin_tools()
    async with session_scope() as db:
        granted = await resolve_tools(db, org_ctx["org_id"], FUND_MANAGER["tool_groups"], "member")
        viewer = await resolve_tools(db, org_ctx["org_id"], FUND_MANAGER["tool_groups"], "viewer")
    assert {"finance_fund_review", "finance_book_set", "finance_time_machine"} <= set(granted)  # no connector needed
    assert not any(n.startswith("search_") for n in granted)  # facts and math only: no web search
    first = initial_tools(granted)
    assert {"finance_fund_review", "finance_book_get", "finance_time_machine", "finance_prices"} <= first
    assert "finance_prices" in viewer and "finance_book_set" not in viewer  # viewers read, never write


async def test_new_workspaces_get_the_fund_manager(db_ready, org_ctx):
    from sqlalchemy import select

    from app.core.db import session_scope
    from app.models import Agent
    from app.services.seed import create_org

    for mode in ("business", "personal"):
        async with session_scope() as db:
            org = await create_org(db, name=f"Fund {mode} {uuid.uuid4().hex[:6]}", mode=mode,
                                   owner_id=org_ctx["user_id"])
            rows = (await db.execute(select(Agent).where(Agent.org_id == org.id))).scalars().all()
            fm = next(a for a in rows if a.slug == "fund-manager")
            assert "finance" in fm.tool_groups and "search" not in fm.tool_groups
            assert "fund-manager" in org.settings["default_agents"]


async def test_existing_workspaces_get_it_once(db_ready):
    from sqlalchemy import delete, select

    from app.agents.defaults import BUSINESS_AGENTS
    from app.core.db import session_scope
    from app.models import Agent, Organization
    from app.services.seed import sync_default_agents

    async with session_scope() as db:
        org = Organization(name="Old", slug="old-" + uuid.uuid4().hex[:8], mode="business", settings={})
        db.add(org)
        await db.flush()
        for spec in BUSINESS_AGENTS:
            if spec["slug"] != "fund-manager":
                db.add(Agent(org_id=org.id, **spec))
        await db.flush()
        org_id = org.id

    async def slugs():
        async with session_scope() as db:
            return set((await db.execute(select(Agent.slug).where(Agent.org_id == org_id))).scalars().all())

    async with session_scope() as db:
        await sync_default_agents(db)
    assert "fund-manager" in await slugs()
    async with session_scope() as db:
        await db.execute(delete(Agent).where(Agent.org_id == org_id, Agent.slug == "fund-manager"))
    async with session_scope() as db:
        await sync_default_agents(db)
    assert "fund-manager" not in await slugs()  # an admin's deletion sticks


async def test_valuation_never_invents_a_cost_and_says_when_the_cap_binds(tool_ctx, market):
    fund = _fund()
    await call(tool_ctx, "finance_book_set", fund=fund, base_currency="INR", cash=200000.0, positions=[
        {"symbol": "RELIANCE.NS", "quantity": 50, "average_price": 2500.0}, {"symbol": "TCS.NS", "quantity": 20}])
    v = (await call(tool_ctx, "finance_book_get", fund=fund))["valuation"]
    rel = v["positions"]["RELIANCE.NS"]
    assert rel["unrealised_gain_base"] == pytest.approx(50 * (rel["price"] - 2500.0), abs=0.05)
    assert v["cost_basis_known"] == 125000.0 and v["positions_without_cost"] == ["TCS.NS"]
    assert "unrealised_gain_base" not in v["positions"]["TCS.NS"]  # no cost on record: no gain is made up
    assert v["invested"] + v["cash"] == pytest.approx(v["nav"], abs=0.01)
    res = await call(tool_ctx, "finance_rebalance", fund=fund, replays=300, years=2)  # 2 holdings x 25 % cap
    assert res["notes"] and "stays idle" in res["notes"][0]
    assert len(set(res["target_weights"].values())) == 2  # the method's own weights, not flattened by the cap


# ============================================================================ Indian ETFs, names and reference series
async def test_search_finds_the_indian_etf_from_a_misspelt_name(tool_ctx, market):
    """The question that failed: 'icic gold etf' must resolve to ICICI Prudential Gold ETF (GOLDIETF.NS)."""
    res = await call(tool_ctx, "finance_search", query="icic gold etf")
    top = res["results"][0]
    assert top["symbol"] == "GOLDIETF.NS" and top["confident"] and top["type"] == "ETF"
    assert top["name"] == "ICICI Prudential Gold ETF" and top["issuer"] == "ICICI Prudential"
    assert top["underlying"] == "Gold" and top["listed"] == "02-Sep-10"
    others = [r["symbol"] for r in res["results"][1:]]
    assert "GOLDBEES.NS" not in others[:1]  # another issuer's gold ETF must not outrank ICICI's
    assert res["type_hint"] == "ETF" and all(r["type"] == "ETF" for r in res["results"])


async def test_search_lists_every_matching_etf_and_companies(tool_ctx, market):
    icici = await call(tool_ctx, "finance_search", query="icici etf")
    assert {"GOLDIETF.NS", "NIFTYIETF.NS", "SILVERIETF.NS", "BANKIETF.NS"} <= {r["symbol"] for r in icici["results"]}
    assert "ICICIBANK.NS" not in {r["symbol"] for r in icici["results"]}  # 'etf' asks for funds, not the bank
    bank = await call(tool_ctx, "finance_search", query="hdfc bank")
    syms = [r["symbol"] for r in bank["results"]]
    assert syms[0] == "HDFCBANK.NS" and "HDB" in syms and "HDFA.F" not in syms  # Frankfurt is not priced here
    us = await call(tool_ctx, "finance_search", query="apple")
    assert us["results"][0]["symbol"] == "AAPL" and us["results"][0]["source"] == "Yahoo search"
    gold = await call(tool_ctx, "finance_search", query="gold futures", kind="FUTURE")
    assert gold["results"][0]["symbol"] == "GC=F"
    nothing = await call(tool_ctx, "finance_search", query="zzqx fund")
    assert nothing["results"] == [] and "No listing matched" in nothing["note"]


@pytest.mark.parametrize("raw,symbol", [("USDINR", "INR=X"), ("usd/inr", "INR=X"), ("USDINR=X", "INR=X"),
                                        ("gc=f", "GC=F"), ("XAUUSD", "GC=F"), ("eurusd=x", "EURUSD=X")])
def test_reference_series_resolve(raw, symbol):
    assert D.resolve_symbol(raw).symbol == symbol


@pytest.mark.parametrize("raw", ["icici gold etf", "ICICIGOLD.NSE", "ICICIGOLD.EQ"])
def test_names_and_bad_suffixes_point_to_search(raw):
    with pytest.raises(ToolError, match="finance_search"):
        D.resolve_symbol(raw)


async def test_prices_profiles_etfs_and_keeps_going_past_a_bad_ticker(tool_ctx, market):
    res = await call(tool_ctx, "finance_prices", symbols=["GOLDIETF.NS", "ICICIGOLD.NS", "INR=X", "GC=F", "^NSEI"])
    by = {i["symbol"]: i for i in res["instruments"]}
    assert by["GOLDIETF.NS"]["type"] == "ETF" and by["GOLDIETF.NS"]["underlying"] == "Gold"
    assert by["GOLDIETF.NS"]["name"] == "ICICI Prudential Gold ETF" and by["GOLDIETF.NS"]["currency"] == "INR"
    assert by["INR=X"]["type"] == "CURRENCY" and by["INR=X"]["currency"] == "INR"
    assert by["GC=F"]["type"] == "FUTURE" and by["GC=F"]["currency"] == "USD"
    assert by["^NSEI"]["type"] == "INDEX"
    assert res["errors"] == [{"symbol": "ICICIGOLD.NS", "error": res["errors"][0]["error"]}]
    assert "finance_search" in res["errors"][0]["error"]
    with pytest.raises(ToolError, match="no chart for ZZZZ"):  # all failed: one plain error
        await call(tool_ctx, "finance_prices", symbols=["ZZZZ"])


async def test_etf_fundamentals_give_its_listing_not_an_error(tool_ctx, market):
    etf = await call(tool_ctx, "finance_fundamentals", symbol="GOLDIETF.NS")
    assert etf["type"] == "ETF" and etf["etf"]["isin"] == "INF109KC1NT3" and "no company statements" in etf["note"]
    for sym, what in (("SPY", "an ETF"), ("^NSEI", "an index"), ("INR=X", "an FX rate"), ("GC=F", "a futures")):
        with pytest.raises(ToolError, match=what):
            await call(tool_ctx, "finance_fundamentals", symbol=sym)
    cal = await D.results_calendar(tool_ctx, "GOLDIETF.NS", "2026-10-23", 21)
    assert cal["flag"] is False and "no company results" in cal["note"]


async def test_time_machine_on_an_indian_gold_etf_and_its_drivers(tool_ctx, market):
    """'Will it grow or go down this week' → a 5-day Time Machine on the ETF, against gold itself."""
    tm = await call(tool_ctx, "finance_time_machine", symbol="GOLDIETF.NS", horizon_days=5, replays=2000,
                    walk_forward_windows=12)
    assert tm["benchmark"] == "^NSEI" and tm["currency"] == "INR" and tm["horizon_days"] == 5
    assert tm["outcomes"]["p5_return"] < 0 < tm["outcomes"]["p95_return"]
    vs_gold = await call(tool_ctx, "finance_time_machine", symbol="GOLDIETF.NS", horizon_days=5, replays=2000,
                         walk_forward_windows=0, benchmark="GC=F")
    assert vs_gold["benchmark"] == "GC=F" and vs_gold["currency"] == "INR"  # gold converted into rupees
    fx = await call(tool_ctx, "finance_time_machine", symbol="USDINR", horizon_days=5, replays=1000,
                    walk_forward_windows=0)
    assert fx["currency"] == "INR" and fx["outcomes"]["p5_return"] < fx["outcomes"]["p95_return"]  # not a flat 1.0
    risk = await call(tool_ctx, "finance_risk", symbols=["GOLDIETF.NS", "INR=X"], years=2)
    assert {r["currency"] for r in risk["instruments"]} == {"INR"}


async def test_funds_hold_etfs_but_not_indices_rates_or_futures(tool_ctx, market):
    fund = _fund()
    for bad, what in (("INR=X", "an FX rate"), ("^NSEI", "an index"), ("GC=F", "a futures")):
        with pytest.raises(ToolError, match=what):
            await call(tool_ctx, "finance_book_set", fund=fund, base_currency="INR", cash=100000.0,
                       positions=[{"symbol": bad, "quantity": 1}])
    await call(tool_ctx, "finance_book_set", fund=fund, base_currency="INR", cash=100000.0, positions=[
        {"symbol": "GOLDIETF.NS", "quantity": 400}, {"symbol": "RELIANCE.NS", "quantity": 20}])
    res = _c(await call(tool_ctx, "finance_fund_review", fund=fund, replays=500, years=2, report=True))
    gold = next(h for h in res["holdings"] if h["symbol"] == "GOLDIETF.NS")
    assert gold["etf"]["underlying"] == "Gold" and gold["events"]["flag"] is False and gold["rating"]
    md = tool_ctx.workspace.resolve(res["report"]["markdown"]).read_text(encoding="utf-8")
    assert "## ETFs held" in md and "ICICI Prudential Gold ETF" in md


async def test_tools_return_what_agents_would_otherwise_compute(tool_ctx, market):
    """The live run's answer computed a daily change and P(fall) itself; the tools now return both."""
    p = (await call(tool_ctx, "finance_prices", symbols=["GOLDIETF.NS"]))["instruments"][0]
    assert p["change_1d"] == pytest.approx(p["last_close"] - p["previous_close"], abs=1e-3)
    tm = await call(tool_ctx, "finance_time_machine", symbol="GOLDIETF.NS", horizon_days=5, replays=1000,
                    walk_forward_windows=0)
    o = tm["outcomes"]
    assert 0 <= o["p_down"] <= 1 and o["p_up"] + o["p_down"] <= 1.0 + 1e-9
