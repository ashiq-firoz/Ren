"""Day Trader: the intraday math, a full simulated session through the engine (clock pinned; Yahoo, NSE and Google
News served by an httpx.MockTransport), Start / Stop, protected holdings, and the desk API with its chat."""
from __future__ import annotations

import asyncio
import time as _time
import uuid
from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import unquote

import httpx
import numpy as np
import pytest

from app.services import daytrader as E
from app.tools import net
from app.tools.base import ToolError, registry
from app.tools.builtin import _dt_data as X
from app.tools.builtin import _dt_desk as K
from app.tools.builtin import _dt_math as T
from app.tools.builtin import _fin_data as D
from app.tools.builtin import daytrade  # noqa: F401  (registers the group)

IST = X.IST
TODAY = date(2026, 11, 4)  # a Wednesday


# ============================================================================ the math
def _bars(rows):
    return [X.Bar(i, *r) for i, r in enumerate(rows)]


def test_opening_range_and_trigger():
    bars = _bars([(100, 100.8, 99.6, 100.2, 1), (100.2, 100.7, 99.8, 100.4, 1), (100.4, 100.8, 100, 100.6, 1),
                  (100.6, 100.8, 100.5, 100.7, 1), (100.7, 101.3, 100.6, 101.2, 1)])
    assert T.opening_range(bars, 3) == (100.8, 99.6)
    assert T.opening_range(bars[:2], 3) is None
    assert T.orb_trigger(bars, 3, 74) == 4  # the first CLOSE above 100.8, not the first touch
    assert T.orb_trigger(bars, 3, 3) is None  # past the entry window
    assert T.orb_trigger(bars, 3, 74, "short") is None


def test_plan_rules_and_refusals():
    p = T.make_plan(101.2, "long", "or_mid", 100.8, 99.6, None, 2.0)
    assert (p["stop"], p["risk_per_share"], p["target"]) == (100.2, 1.0, 103.2)
    s = T.make_plan(99.0, "short", "or_low", 100.8, 99.6, None, 1.5)
    assert s["stop"] == 100.8 and s["target"] == round(99.0 - 1.5 * 1.8, 2)
    with pytest.raises(T.PlanError, match="wrong side"):
        T.make_plan(99.0, "long", "or_mid", 100.8, 99.6, None, 2.0)
    with pytest.raises(T.PlanError, match="too tight"):
        T.make_plan(100.21, "long", "or_mid", 100.21, 100.2, None, 2.0)
    with pytest.raises(T.PlanError, match="ATR"):
        T.make_plan(100.0, "long", "atr", None, None, None, 2.0)


def test_groww_charges_and_sizing():
    c = T.charges(100_000, 101_000)
    assert c["brokerage"] == 40.0  # ₹20 cap on each order
    assert c["stt"] == round(101_000 * 0.025 / 100, 2) and c["stamp_duty"] == 3.0
    assert c["gst"] == round((40 + (201_000 * 0.00297 + 201_000 * 0.0001) / 100) * 0.18, 2)
    assert T.charges(1_000, 0)["brokerage"] == 5.0  # the ₹5 minimum
    s = {"risk_per_trade_pct": 0.5, "max_position_pct": 25.0}
    z = T.size(100_000, 100_000, 100.0, 1.0, s)
    assert z["quantity"] == 250 and z["binding"] == "position_cap"  # 500 by risk, 250 by the 25 % cap
    assert T.size(100_000, 5_000, 100.0, 1.0, s)["binding"] == "cash"
    assert T.fill(100.0, "buy", 5) == 100.05 and T.fill(100.0, "sell", 5) == 99.95


def _pool(n=30, drift=0.0):
    rng = np.random.default_rng(1)
    sessions = []
    for d in range(n):
        p, rows = 100.0, []
        for _ in range(X.SESSION_BARS):
            c = p * (1 + drift + rng.normal(0, 0.002))
            rows.append((p, max(p, c) * 1.001, min(p, c) * 0.999, c, 1.0))
            p = c
        sessions.append((f"2026-09-{d + 1:02d}", _bars(rows)))
    return sessions


def test_intraday_time_machine():
    sessions = _pool()
    pool = T.build_pool(sessions)
    assert pool.shape == (X.SESSION_BARS, 30, 4)
    a = T.simulate(pool, 100.0, 99.0, 102.0, 10, 71, replays=500, seed=19)
    b = T.simulate(pool, 100.0, 99.0, 102.0, 10, 71, replays=500, seed=19)
    assert a["p_target"] == b["p_target"] and a["bands"] == b["bands"]
    assert a["p_target"] + a["p_stop"] + a["p_neither"] == pytest.approx(1.0, abs=1e-3)
    assert a["from"] == "10:10" and a["until"] == "15:15" and len(a["bands"]) == 71 - 10
    assert a["verdict"]
    up = T.simulate(T.build_pool(_pool(drift=0.001)), 100.0, 99.0, 102.0, 10, 71, replays=500, seed=19)
    assert up["p_target"] > a["p_target"]  # a drifting pool reaches the target more often
    with pytest.raises(T.PlanError, match="at least 20"):
        T.simulate(T.build_pool(_pool(10)), 100.0, 99.0, 102.0, 10, 71)
    h = T.history_replay(sessions, 3, "or_mid", 2.0, 71)
    assert h["sessions"] == 30 and h["triggered"] == h["target"] + h["stop"] + h["flat_by"]


def test_entry_checks_spell_out_every_limit():
    s = {**K.DtSettings().model_dump(), "max_trades_per_day": 2}
    day = {"trades": 2, "target_hit": True, "loss_limit_hit": False}
    why = T.entry_checks(s, day, symbol="X.NS", side="short", quantity=0, value=0, cash=1000, equity=1000,
                         open_symbols=set(), open_count=0, holdings={"X.NS"},
                         tm={"p_target": 0.1, "p_stop": 0.8, "r_at_target": 2.0, "avg_R": -0.4}, now_hhmm="15:00")
    text = " | ".join(why)
    for bit in ("target is already reached", "entry window", "2 trades already", "short selling is off",
                "protected holding", "not even one share", "average R", "leans toward the stop"):
        assert bit in text, bit


# ============================================================================ a synthetic NSE
def _ts(d: date, slot: int) -> int:
    return int(datetime.combine(d, time(9, 15), IST).timestamp()) + slot * 300


def _past_days(n=60) -> list[date]:
    out, d = [], TODAY - timedelta(days=1)
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return list(reversed(out))


def _random_day(rng, p0, vol=0.002):
    rows, p = [], p0
    for _ in range(X.SESSION_BARS):
        c = p * (1 + rng.normal(0, vol))
        rows.append((p, max(p, c) * (1 + abs(rng.normal(0, vol / 2))), min(p, c) * (1 - abs(rng.normal(0, vol / 2))),
                     c, 1000 * (1 + rng.random())))
        p = c
    return rows


def _today_rows(sym: str) -> list[tuple]:
    if sym == "BREAKCO.NS":  # a clean breakout at the 09:30-09:35 bar, then a steady climb on heavy volume
        rows = [(100.0, 100.8, 99.6, 100.2, 8000), (100.2, 100.7, 99.8, 100.4, 8000), (100.4, 100.8, 100.0, 100.6, 8000),
                (100.6, 101.3, 100.5, 101.2, 9000)]
        p = 101.2
        while len(rows) < X.SESSION_BARS:
            c = p + 0.25
            rows.append((p, c + 0.1, p - 0.05, c, 9000))
            p = c
        return rows
    if sym == "FLATCO.NS":
        return [(50.0, 50.4, 49.9, 50.1, 900)] * X.SESSION_BARS
    rng = np.random.default_rng(hash(sym) % 2**32)
    return _random_day(rng, 200.0)


SYMS = ["BREAKCO.NS", "FLATCO.NS", "DOWNCO.NS"]


def _chart(sym: str) -> dict:
    rng = np.random.default_rng(7 + SYMS.index(sym) if sym in SYMS else 99)
    stamps, cols = [], {k: [] for k in ("open", "high", "low", "close", "volume")}
    p0 = {"BREAKCO.NS": 100.0, "FLATCO.NS": 50.0, "DOWNCO.NS": 200.0}.get(sym, 20000.0)
    days = _past_days() + ([] if sym == "^NSEI" and HOLIDAY[0] else [TODAY])
    for d in days:
        rows = _today_rows(sym) if d == TODAY and sym != "^NSEI" else _random_day(rng, p0)
        for slot, (o, h, lo, c, v) in enumerate(rows):
            stamps.append(_ts(d, slot))
            for k, val in zip(("open", "high", "low", "close", "volume"), (o, h, lo, c, v)):
                cols[k].append(round(val, 4))
    meta = {"currency": "INR", "symbol": sym, "exchangeTimezoneName": "Asia/Kolkata", "longName": f"{sym} Ltd",
            "regularMarketPrice": PRICES.get(sym, cols["close"][-1]), "chartPreviousClose": p0}
    return {"chart": {"result": [{"meta": meta, "timestamp": stamps, "indicators": {"quote": [cols]}}], "error": None}}


PRICES: dict[str, float] = {}
HOLIDAY = [False]
CLOCK = [datetime(2026, 11, 4, 9, 10, tzinfo=IST)]
NIFTY = "Company Name,Industry,Symbol,Series,ISIN Code\n" + "".join(
    f"{s.split('.')[0].title()} Ltd,Test,{s.split('.')[0]},EQ,INE000000{i}\n" for i, s in enumerate(SYMS))
EQUITY = ("SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, MARKET LOT, ISIN NUMBER, FACE VALUE\n"
          "BREAKCO,Break Co Limited,EQ,01-JAN-2000,1,1,INE0000001,1\nFLATCO,Flat Co Limited,EQ,01-JAN-2000,1,1,INE2,1\n"
          "DOWNCO,Down Co Limited,EQ,01-JAN-2000,1,1,INE3,1\n")
RSS = ("<rss><channel><item><title>Break Co bags Rs 500 crore order from NTPC - Economic Times</title>"
       "<pubDate>Wed, 04 Nov 2026 03:00:00 GMT</pubDate><link>https://example.com/1</link>"
       "<source url=\"https://et.example\">Economic Times</source></item></channel></rss>")


def _handler(request: httpx.Request) -> httpx.Response:
    host, path = request.url.host, unquote(request.url.path)
    if host.endswith("finance.yahoo.com"):
        if path.startswith("/v8/finance/chart/"):
            sym = path.rsplit("/", 1)[1]
            if sym in SYMS or sym == "^NSEI":
                return httpx.Response(200, json=_chart(sym))
            return httpx.Response(404, json={"chart": {"result": None, "error": {"description": "No data"}}})
        if path == "/v7/finance/spark":
            syms = request.url.params.get("symbols", "").split(",")
            ts = int(CLOCK[0].timestamp())
            return httpx.Response(200, json={"spark": {"result": [
                {"symbol": s, "response": [{"meta": {"regularMarketPrice": PRICES[s], "regularMarketTime": ts,
                                                     "chartPreviousClose": 100.0}}]} for s in syms if s in PRICES]}})
    if host == "nsearchives.nseindia.com":
        if path.endswith("ind_nifty50list.csv"):
            return httpx.Response(200, text=NIFTY)
        if path.endswith("EQUITY_L.csv"):
            return httpx.Response(200, text=EQUITY)
        if path.endswith("eq_etfseclist.csv"):
            return httpx.Response(200, text="Symbol,Underlying Asset,SecurityName,DateofListing\n")
    if host == "news.google.com":
        q = request.url.params.get("q", "")
        return httpx.Response(200, text=RSS if q.startswith("Break Co") else "<rss><channel></channel></rss>")
    return httpx.Response(404, text="not found")


@pytest.fixture
def nse(monkeypatch):
    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler), follow_redirects=True)
    monkeypatch.setattr(net, "http", lambda: client)
    monkeypatch.setattr(D, "utc_now", lambda: CLOCK[0].astimezone(UTC))
    PRICES.clear()
    PRICES.update({"BREAKCO.NS": 100.6, "FLATCO.NS": 50.1, "DOWNCO.NS": 199.0})
    HOLIDAY[0] = False
    D.clear_cache()
    yield
    D.clear_cache()


async def _at(org: str, desk: str, hh: int, mm: int, day: date = TODAY):
    CLOCK[0] = datetime.combine(day, time(hh, mm), IST)
    D.clear_cache()
    return await E.tick(org, desk)


async def _funded(org: str, **settings) -> str:
    desk = "t-" + uuid.uuid4().hex[:8]
    async with K.lock(org, desk):
        st = K.fund(K.load(org, desk), 100_000)
        st = K.update_settings(st, {"focus_size": 3, "replays": 400, **settings})
        st["holdings"] = [{"symbol": "FLATCO.NS", "quantity": 10.0, "average_price": 40.0}]
        K.save(org, desk, st)
    return desk


# ============================================================================ the engine
async def test_a_full_session(tool_ctx, nse, monkeypatch):
    org = tool_ctx.org_id
    desk = await _funded(org, target_profit_pct=0.5)
    real = T.simulate

    def favourable(*a, **k):  # the Time Machine itself is tested above; here it must let the trade through
        res = real(*a, **k)
        res.update(p_target=0.6, p_stop=0.3, p_neither=0.1, avg_R=0.5, verdict="Leans toward the target (test).")
        return res

    monkeypatch.setattr(T, "simulate", favourable)
    CLOCK[0] = datetime.combine(TODAY, time(9, 10), IST)
    await E.start(org, desk)
    await asyncio.gather(*E._background)
    v = await E.view(org, desk)
    assert v["running"] and v["today"]["phase"] == "pre_open" and "09:15" in v["today"]["status_line"]

    st = await _at(org, desk, 9, 20)
    assert st["day"]["start_equity"] == 100_000 and not st["day"]["scan_done"]

    st = await _at(org, desk, 9, 31)  # the opening range (09:15-09:30) is complete: the morning scan
    assert st["day"]["scan_done"] and st["day"]["trading_day"] is True
    focus = K.focus(org, desk, TODAY.isoformat())
    top = focus["focus"][0]
    assert top["symbol"] == "BREAKCO.NS" and top["status"] == "watching"
    assert top["news"]["count"] == 1 and "order_win" in top["news"]["tags"]
    assert top["tm"]["planned"] and top["chart"] and focus["focus_chart"]
    for path in (top["chart"], focus["focus_chart"]):
        assert (K.desk_root(org, desk).parents[2] / path).stat().st_size > 1000

    PRICES["BREAKCO.NS"] = 101.4
    st = await _at(org, desk, 9, 41)  # the 09:30-09:35 bar closed above the range: buy at the live price
    assert len(st["positions"]) == 1
    pos = st["positions"][0]
    assert pos["symbol"] == "BREAKCO.NS" and pos["entry_price"] == T.fill(101.4, "buy", 5)
    assert pos["stop"] == 100.2 and pos["quantity"] == 246  # the 25 % position cap binds
    assert st["cash"] < 100_000 - 246 * 101.4
    assert any(e["kind"] == "buy" for e in K.activity(org, desk, TODAY.isoformat()))

    PRICES["BREAKCO.NS"] = 104.5
    st = await _at(org, desk, 10, 31)  # the climb crossed the target: sold there; the 0.5 % daily target is reached
    assert not st["positions"]
    t = K.trades(org, desk)[0]
    assert t["exit_reason"] == "target" and t["pnl"] > 0 and t["r_multiple"] > 1.9
    assert st["day"]["wins"] == 1 and st["day"]["target_hit"]
    v = await E.view(org, desk)
    assert v["today"]["target_hit"] and "target was reached" in v["today"]["status_line"]
    assert v["holdings"][0] == {"symbol": "FLATCO.NS", "quantity": 10.0, "average_price": 40.0,
                                "last_price": 50.1, "value": 501.0, "protected": True}

    st = await _at(org, desk, 15, 16)
    assert st["day"]["squared_off"]
    st = await _at(org, desk, 17, 31)
    assert st["day"]["report_done"]
    rep = K.results(org, desk)[-1]
    assert rep["trades"] == 1 and rep["pnl"] > 0 and rep["target_hit"]
    md = (K.desk_root(org, desk).parents[2] / rep["report"]).read_text(encoding="utf-8")
    assert "# Day Trader report — 2026-11-04" in md and "BREAKCO.NS" in md and "Simulation" in md
    v = await E.view(org, desk)
    assert v["reports"][0]["date"] == "2026-11-04" and v["today"]["phase"] == "closed"

    st = await E.stop(org, desk)
    assert not st["running"] and st["holdings"][0]["symbol"] == "FLATCO.NS"  # holdings are never touched


async def test_stop_squares_off_open_positions(tool_ctx, nse, monkeypatch):
    org = tool_ctx.org_id
    desk = await _funded(org, min_avg_r=-1)
    real = T.simulate
    monkeypatch.setattr(T, "simulate", lambda *a, **k: {**real(*a, **k), "p_target": 0.6, "p_stop": 0.3,
                                                         "avg_R": 0.4})
    CLOCK[0] = datetime.combine(TODAY, time(9, 20), IST)
    await E.start(org, desk)
    await asyncio.gather(*E._background)
    await _at(org, desk, 9, 31)
    PRICES["BREAKCO.NS"] = 101.4
    st = await _at(org, desk, 9, 41)
    assert len(st["positions"]) == 1
    PRICES["BREAKCO.NS"] = 101.0
    st = await E.stop(org, desk, square=True)
    assert not st["positions"] and not st["running"]
    assert K.trades(org, desk)[0]["exit_reason"] == "stopped"
    assert await E.tick(org, desk) is None  # a stopped desk does nothing


async def test_weekend_holiday_and_stale_breakouts(tool_ctx, nse):
    org = tool_ctx.org_id
    desk = await _funded(org)
    CLOCK[0] = datetime.combine(date(2026, 11, 7), time(10, 0), IST)  # a Saturday
    await E.start(org, desk)
    await asyncio.gather(*E._background)
    v = await E.view(org, desk)
    assert v["today"]["phase"] == "weekend" and "Weekend" in v["today"]["status_line"]

    desk2 = await _funded(org)
    HOLIDAY[0] = True  # NIFTY prints nothing today
    CLOCK[0] = datetime.combine(TODAY, time(9, 40), IST)
    await E.start(org, desk2)
    await asyncio.gather(*E._background)
    v = await E.view(org, desk2)
    assert v["today"]["phase"] == "holiday"

    HOLIDAY[0] = False
    D.clear_cache()  # NIFTY's holiday bars are cached from the step above
    desk3 = await _funded(org)
    CLOCK[0] = datetime.combine(TODAY, time(11, 0), IST)  # started long after BREAKCO's 09:35 breakout
    await E.start(org, desk3)
    await asyncio.gather(*E._background)
    st = await _at(org, desk3, 11, 1)
    assert not st["positions"]
    f = next(x for x in K.focus(org, desk3, TODAY.isoformat())["focus"] if x["symbol"] == "BREAKCO.NS")
    assert f["status"] == "skipped" and "stale" in f["skip_reason"]


async def test_start_needs_money_and_holdings_stay_protected(tool_ctx, nse):
    org = tool_ctx.org_id
    with pytest.raises(ToolError, match="fund"):
        await E.start(org, "t-" + uuid.uuid4().hex[:8])
    desk = await _funded(org)
    CLOCK[0] = datetime.combine(TODAY, time(10, 0), IST)
    spec = registry.get("dt_trade")
    with pytest.raises(ToolError, match="protected holding"):
        await spec.handler(tool_ctx, **spec.validate({"symbol": "FLATCO.NS", "action": "close", "desk": desk}))
    with pytest.raises(ToolError, match="1,000"):
        async with K.lock(org, desk):
            K.fund(K.load(org, desk), 10)
    with pytest.raises(ToolError, match="09:15"):
        K.update_settings(K.load(org, desk), {"entry_end": "16:00"})


async def test_dt_time_machine_tool(tool_ctx, nse):
    CLOCK[0] = datetime.combine(TODAY, time(10, 0), IST)
    spec = registry.get("dt_time_machine")
    res = await spec.handler(tool_ctx, **spec.validate({"symbol": "BREAKCO.NS", "chart": True}))
    assert res["session"] == "2026-11-04" and res["replay_from"] == "10:00" and res["until"] == "15:15"
    assert 0 <= res["odds"]["p_target"] <= 1 and res["history"].startswith("History:")
    assert res["chart"].endswith(".png") and res["seed"] == 19


# ============================================================================ the API and the desk chat
@pytest.fixture(scope="module")
def client(db_ready):
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app()) as c:
        yield c


def test_desk_api_and_chat(client, nse):
    r = client.post("/api/auth/register", json={"email": f"dt-{uuid.uuid4().hex[:6]}@ren.dev",
                                                "password": "supersecret1", "name": "Desk User",
                                                "org_name": "Desk Co", "mode": "business"})
    assert r.status_code in (200, 201), r.text
    d = r.json()
    h = {"Authorization": f"Bearer {d['access_token']}", "X-Org-Id": d["orgs"][0]["id"]}
    CLOCK[0] = datetime.combine(date(2026, 11, 7), time(10, 0), IST)  # a Saturday: Start runs no market step
    v = client.get("/api/daytrader/desk", headers=h).json()
    assert v["exists"] is False and v["running"] is False and v["today"]["phase"] == "stopped"
    assert set(v) >= {"settings", "wallet", "today", "positions", "holdings", "trades", "focus", "focus_chart",
                      "activity", "reports", "equity_curve", "market", "disclaimer"}
    assert client.post("/api/daytrader/desk/start", headers=h).status_code == 400  # no money yet
    v = client.post("/api/daytrader/desk/fund", json={"amount": 250000}, headers=h).json()
    assert v["exists"] and v["wallet"]["cash"] == 250000
    bad = client.patch("/api/daytrader/desk/settings", json={"target_profit_pct": -1}, headers=h)
    assert bad.status_code == 400
    v = client.patch("/api/daytrader/desk/settings", json={"target_profit_pct": 5, "protect_holdings": True},
                     headers=h).json()
    assert v["settings"]["target_profit_pct"] == 5
    v = client.post("/api/daytrader/desk/holdings", json={"holdings": [{"symbol": "NSE:FLATCO", "quantity": 3}]},
                    headers=h).json()
    assert v["holdings"][0]["symbol"] == "FLATCO.NS" and v["holdings"][0]["protected"]
    v = client.post("/api/daytrader/desk/start", headers=h).json()
    assert v["running"] and v["today"]["phase"] == "weekend"
    v = client.post("/api/daytrader/desk/stop", json={"square_off": True}, headers=h).json()
    assert not v["running"]

    msgs = client.post("/api/daytrader/chat", json={"message": "How is the desk set up?"}, headers=h).json()["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant"] and msgs[1]["status"] == "pending" and msgs[1]["task_id"]
    assert client.post("/api/daytrader/chat", json={"message": "again"}, headers=h).status_code == 400  # one at a time
    deadline = _time.time() + 20
    while _time.time() < deadline:  # this workspace has no model provider, so the task ends quickly
        msgs = client.get("/api/daytrader/chat", headers=h).json()["messages"]
        if msgs[1]["status"] != "pending":
            break
        _time.sleep(0.3)
    assert msgs[1]["status"] in ("done", "failed") and msgs[1]["content"]


async def test_a_manual_scan_shows_on_a_desk_that_never_started(tool_ctx, nse):
    org = tool_ctx.org_id
    desk = await _funded(org)
    CLOCK[0] = datetime.combine(TODAY, time(20, 0), IST)  # evening: the market is closed
    async with K.lock(org, desk):
        await E.scan(org, desk, K.load(org, desk), CLOCK[0])
    v = await E.view(org, desk)
    assert not v["running"] and v["focus"] and v["focus"][0]["symbol"] == "BREAKCO.NS" and v["focus_chart"]


async def test_starting_in_the_evening_waits_for_the_next_session(tool_ctx, nse):
    org = tool_ctx.org_id
    desk = await _funded(org)
    CLOCK[0] = datetime.combine(TODAY, time(21, 0), IST)
    await E.start(org, desk)
    await asyncio.gather(*E._background)
    st = await _at(org, desk, 21, 5)
    assert st["day"]["joined_late"] and not st["day"]["report_done"] and not K.results(org, desk)
    v = await E.view(org, desk)
    assert v["running"] and "next NSE session" in v["today"]["status_line"]
    st = await _at(org, desk, 9, 31, TODAY + timedelta(days=1))  # the next morning is a fresh session
    assert st["day"]["date"] == "2026-11-05" and not st["day"].get("joined_late")
