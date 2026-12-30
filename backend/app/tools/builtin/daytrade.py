"""Day trading (simulation) group: the Day Trader's desk on live NSE prices — status, settings, wallet, start / stop,
the morning scan, the intraday Time Machine, tagged news, manual paper trades, reports and history.

The desk's engine (`app/services/daytrader.py`) trades by rules once started; these tools let the agent explain,
inspect and steer it. Paper only: no tool reaches a broker.
"""
from __future__ import annotations

import asyncio
from typing import Any, Literal

from app.services import daytrader as E
from app.tools.base import Risk, ToolContext, ToolError, ToolGroup
from app.tools.builtin import _dt_data as X
from app.tools.builtin import _dt_desk as K
from app.tools.builtin import _dt_math as T
from app.tools.builtin import _fin_math as M

daytrade = ToolGroup(
    "daytrade", "Day Trading (simulation)",
    "A paper intraday desk on live NSE prices: wallet, settings, start / stop, the morning scan (opening ranges, "
    "volume, tagged news), the intraday Time Machine, manual paper trades, daily reports and history. Never reaches "
    "a broker.",
    prefix="dt", icon="trending-up", category="data",
)


def _desk(name: str | None) -> str:
    return K.desk_name(name)


def _compact(v: dict[str, Any]) -> dict[str, Any]:
    """The desk view without the bulk (charts, every headline, the full activity log)."""
    focus = [{k: f.get(k) for k in ("rank", "symbol", "name", "score", "reasons", "status", "skip_reason", "last_price",
                                     "change_pct", "or_high", "or_low", "tm", "chart")}
             | {"news": {k: f["news"].get(k) for k in ("count", "tags", "latest")}} for f in v["focus"]]
    return {**{k: v[k] for k in ("desk", "exists", "running", "started_at", "stopped_at", "wallet", "today",
                                 "positions", "holdings", "trades", "focus_chart", "scan", "market", "disclaimer")},
            "settings": v["settings"], "focus": focus, "activity": v["activity"][:25],
            "reports": v["reports"][:5]}


@daytrade.tool(risk=Risk.LOW, scope="read", timeout=60)
async def status(ctx: ToolContext, desk: str = "main") -> dict:
    """The desk right now: running or stopped, the phase of the NSE day, wallet (cash, equity, total P&L), today's
    P&L against the target, open positions at live prices, protected holdings, today's trades, the stocks to focus
    with their Time Machine odds, recent activity and reports. Quote these figures; do not compute your own.

    Args:
        desk: Desk name (default "main").
    """
    return _compact(await E.view(ctx.org_id, _desk(desk)))


@daytrade.tool(risk=Risk.MEDIUM, scope="write", timeout=60)
async def settings(ctx: ToolContext, changes: dict[str, Any], desk: str = "main") -> dict:
    """Change the desk's settings. Only what the user asked for: target_profit_pct, max_daily_loss_pct,
    risk_per_trade_pct, max_position_pct, max_trades_per_day, max_open_positions, target_r, stop_rule (or_mid / or_low
    / atr), or_minutes, entry_start, entry_end, flat_by, report_at (HH:MM IST), protect_holdings, allow_short, universe
    (NIFTY50 / WATCHLIST), watchlist (tickers), slippage_bps, focus_size, min_avg_r, replays, seed.

    Args:
        changes: The settings to change, e.g. {"target_profit_pct": 5, "protect_holdings": true}.
        desk: Desk name (default "main").
    """
    d = _desk(desk)
    async with K.lock(ctx.org_id, d):
        st = K.update_settings(K.load(ctx.org_id, d), changes)
        K.save(ctx.org_id, d, st)
    return {"saved": True, "settings": st["settings"]}


@daytrade.tool(risk=Risk.MEDIUM, scope="write", timeout=60)
async def fund(ctx: ToolContext, amount: float, desk: str = "main") -> dict:
    """Set the simulation wallet to this many rupees (a fresh start; refused while positions are open). Only when the
    user asks.

    Args:
        amount: Simulated rupees, e.g. 100000.
        desk: Desk name (default "main").
    """
    d = _desk(desk)
    async with K.lock(ctx.org_id, d):
        st = K.fund(K.load(ctx.org_id, d), amount)
        K.save(ctx.org_id, d, st)
        K.log(ctx.org_id, d, X.now_ist().date().isoformat(), "info", f"Wallet set to ₹{amount:,.2f} (simulation)")
    return {"cash": st["cash"], "note": "Simulated money: nothing was transferred."}


@daytrade.tool(risk=Risk.MEDIUM, scope="write", timeout=60)
async def start(ctx: ToolContext, desk: str = "main") -> dict:
    """Start the desk: from now on it trades every NSE session by its rules until stopped. Only when the user asks.

    Args:
        desk: Desk name (default "main").
    """
    st = await E.start(ctx.org_id, _desk(desk))
    return {"running": st["running"], "started_at": st["started_at"]}


@daytrade.tool(risk=Risk.MEDIUM, scope="write", timeout=120)
async def stop(ctx: ToolContext, square_off: bool = True, desk: str = "main") -> dict:
    """Stop the desk: no new entries; with square_off, every open position is closed at the live price. Only when the
    user asks.

    Args:
        square_off: Close open positions at the live price (default true).
        desk: Desk name (default "main").
    """
    st = await E.stop(ctx.org_id, _desk(desk), square_off)
    return {"running": st["running"], "open_positions": len(st["positions"]), "cash": st["cash"]}


@daytrade.tool(risk=Risk.MEDIUM, scope="write", timeout=300)
async def scan(ctx: ToolContext, desk: str = "main") -> dict:
    """Run the morning scan now: the universe's opening ranges, volume and tagged news → the stocks to focus → the
    Time Machine and the history replay for each, with charts. Outside market hours it uses the latest session.

    Args:
        desk: Desk name (default "main").
    """
    d = _desk(desk)
    async with K.lock(ctx.org_id, d):
        st = K.load(ctx.org_id, d)
        doc = await E.scan(ctx.org_id, d, st, X.now_ist())
    return {k: doc[k] for k in ("date", "session", "universe", "loaded", "missing", "focus_chart")} | {
        "focus": [{k: f.get(k) for k in ("rank", "symbol", "score", "reasons", "status", "skip_reason", "tm", "chart")}
                  for f in doc["focus"]]}


@daytrade.tool(risk=Risk.LOW, scope="read", timeout=120, risk_fn=lambda a: Risk.MEDIUM if a.get("chart") else Risk.LOW)
async def time_machine(ctx: ToolContext, symbol: str, side: Literal["long", "short"] = "long",
                       entry: float | None = None, stop: float | None = None, target: float | None = None,
                       chart: bool = False, desk: str = "main") -> dict:
    """The intraday Time Machine for one NSE stock: replay the rest of today's session thousands of times from the
    stock's own 5-minute bars at the same time of day over its last ~60 sessions, and re-run the same breakout rule on
    each of those sessions. Gives target-first / stop-first / neither odds, the price range at the flat-by time, the
    average R and the verdict. Without levels it plans the desk's own trade: entry at the live price (or, before
    09:30, at the opening-range breakout), stop by the desk's stop rule, target at its R.

    Args:
        symbol: An NSE ticker, e.g. RELIANCE.NS (find it with finance_search if you only have a name).
        side: long (buy) or short (sell first).
        entry: Entry price; default the live price.
        stop: Stop price; default the desk's stop rule.
        target: Target price; default target_r x the risk.
        chart: Also save the fan chart PNG.
        desk: Desk name whose settings to use (default "main").
    """
    d = _desk(desk)
    s = K.load(ctx.org_id, d)["settings"]
    x = await X.intraday(symbol)
    now = X.now_ist()
    today = now.date().isoformat()
    session = today if x.today(today) else (x.days()[-1] if x.days() else today)
    bars = x.today(session)
    or_n = s["or_minutes"] // X.BAR_MIN
    rng = T.opening_range(bars, or_n)
    last = E._slot_ending(s["flat_by"])
    live = session == today and bars and len(bars) >= or_n
    k = bars[-1].slot if live else or_n - 1
    if entry is None:
        q = (await X.quotes([x.symbol])).get(x.symbol) or {}
        entry = q.get("price") or (bars[-1].c if bars else x.price)
        if not live and rng:
            entry = rng[0] if side == "long" else rng[1]
    try:
        if stop is None or target is None:
            plan = T.make_plan(round(float(entry), 2), side, s["stop_rule"], rng[0] if rng else None,
                               rng[1] if rng else None, T.atr(bars), s["target_r"])
            stop = stop if stop is not None else plan["stop"]
            target = target if target is not None else plan["target"]
        risk = (entry - stop) if side == "long" else (stop - entry)
        plan = {"entry": round(float(entry), 2), "stop": stop, "target": target, "risk_per_share": round(risk, 2)}
        pool_days = x.full_days(session)
        tm = await asyncio.to_thread(T.simulate, T.build_pool(pool_days), plan["entry"], stop, target, k, last,
                                     replays=s["replays"], seed=s["seed"], side=side)
    except (T.PlanError, M.FinMathError) as e:
        raise ToolError(f"{x.symbol}: {e}") from e
    hist = T.history_replay(pool_days, or_n, s["stop_rule"], s["target_r"], last, side)
    out = {"symbol": x.symbol, "session": session, "side": side, "plan": plan,
           "replay_from": tm["from"], "until": tm["until"],
           "odds": {k2: tm[k2] for k2 in ("p_target", "p_stop", "p_neither", "p_green", "avg_R", "r_at_target")},
           "price_at_until": {"median": tm["median_close"], "p5": tm["p5_close"], "p95": tm["p95_close"]},
           "verdict": tm["verdict"], "notes": tm["notes"], "history": T.history_line(hist),
           "history_detail": {k2: hist[k2] for k2 in ("sessions", "triggered", "target", "stop", "flat_by", "avg_R")},
           "replays": tm["replays"], "seed": tm["seed"], "pool_sessions": tm["pool_sessions"],
           "note": "A simulation from the stock's own recent sessions, not a prediction. Repeat with the same seed."}
    if chart:
        from app.tools.builtin import _dt_charts as C

        path = K.day_dir(ctx.org_id, d, today) / f"tm-{x.symbol}-adhoc.png"
        await asyncio.to_thread(C.tm_chart, path, tm, plan, f"Time Machine · {x.symbol}",
                                f"{tm['replays']:,} replays {tm['from']}-{tm['until']} IST, seed {tm['seed']}")
        out["chart"] = K.vpath(ctx.org_id, d, "days", today, path.name)
    return out


@daytrade.tool(risk=Risk.LOW, scope="read", timeout=60)
async def news(ctx: ToolContext, symbols: list[str], hours: int = 24) -> dict:
    """Recent headlines per NSE stock (Google News, India edition), newest first, each with its time, source, link
    and keyword tags (results, order_win, deal, block_deal, analyst, capital, promoter, people, regulatory, legal,
    risk, halt, macro). Tags say what a headline is about, not whether it is good or bad.

    Args:
        symbols: Up to 10 NSE tickers, e.g. ["RELIANCE.NS", "TCS.NS"].
        hours: How far back (1-72).
    """
    if not symbols or len(symbols) > 10 or not 1 <= hours <= 72:
        raise ToolError("give 1-10 tickers and hours between 1 and 72")
    syms = [X.D.resolve_symbol(s).symbol for s in symbols]
    names = await X.company_names(syms)
    rows = await asyncio.gather(*(X.headlines(s, names.get(s), hours=hours) for s in syms))
    return {"hours": hours, "news": {s: r for s, r in zip(syms, rows)},
            "note": "Headlines are leads, not facts: they say what was reported, with its time and source."}


@daytrade.tool(risk=Risk.MEDIUM, scope="write", timeout=120)
async def trade(ctx: ToolContext, symbol: str, action: Literal["buy", "short", "close"], quantity: int | None = None,
                desk: str = "main") -> dict:
    """A manual paper trade at the live price, only when the user asks for one: buy (or short) with the desk's stop and
    target and the same risk checks as the engine, or close the desk's open position in a stock. Protected holdings
    are never sold. Fills: live price ± slippage, Groww's intraday charges.

    Args:
        symbol: An NSE ticker, e.g. TCS.NS.
        action: buy, short, or close (an open desk position).
        quantity: Shares; default the desk's sizing (risk budget, position cap, cash).
        desk: Desk name (default "main").
    """
    d = _desk(desk)
    sym = X.D.resolve_symbol(symbol).symbol
    now = X.now_ist()
    if not (now.weekday() < 5 and "09:15" <= E.hhmm(now) < "15:30"):
        raise ToolError("NSE is closed: paper trades fill at live prices during the session (09:15-15:30 IST)")
    async with K.lock(ctx.org_id, d):
        st = K.load(ctx.org_id, d)
        s = st["settings"]
        if st["day"].get("date") != now.date().isoformat():
            await E.roll_day(ctx.org_id, d, st, now.date().isoformat())
        if action == "close":
            pos = next((p for p in st["positions"] if p["symbol"] == sym), None)
            if pos is None:
                if sym in {h["symbol"] for h in st["holdings"]} and s["protect_holdings"]:
                    raise ToolError(f"{sym} is a protected holding: the desk never sells it")
                raise ToolError(f"no open desk position in {sym}")
            q = (await X.quotes([sym])).get(sym)
            if not q:
                raise ToolError(f"no live price for {sym}")
            res = E.close_position(ctx.org_id, d, st, pos,
                                   T.fill(q["price"], "sell" if pos["side"] == "long" else "buy", s["slippage_bps"]),
                                   "manual", K.now_iso(), f", live {q['price']:,.2f}")
            K.save(ctx.org_id, d, st)
            return {"closed": sym, **res, "cash": st["cash"]}
        side = "long" if action == "buy" else "short"
        x = await X.intraday(sym)
        bars = x.today(now.date().isoformat())
        or_n = s["or_minutes"] // X.BAR_MIN
        rng = T.opening_range(bars, or_n)
        q = (await X.quotes([sym])).get(sym)
        if not q:
            raise ToolError(f"no live price for {sym}")
        px = T.fill(q["price"], "buy" if side == "long" else "sell", s["slippage_bps"])
        try:
            plan = T.make_plan(px, side, s["stop_rule"] if rng else "atr", rng[0] if rng else None,
                               rng[1] if rng else None, T.atr(bars), s["target_r"])
            tm = await asyncio.to_thread(T.simulate, T.build_pool(x.full_days(now.date().isoformat())), px,
                                         plan["stop"], plan["target"], bars[-1].slot if bars else or_n - 1,
                                         E._slot_ending(s["flat_by"]), replays=s["replays"], seed=s["seed"], side=side)
        except (T.PlanError, M.FinMathError) as e:
            raise ToolError(f"{sym}: {e}") from e
        quotes = await E.live_prices([p["symbol"] for p in st["positions"]])
        equity = E.equity_of(st, quotes)
        sz = T.size(equity, st["cash"], px, plan["risk_per_share"], s)
        qty = int(quantity) if quantity else sz["quantity"]
        why = T.entry_checks(s, st["day"], symbol=sym, side=side, quantity=qty, value=qty * px, cash=st["cash"],
                             equity=equity, open_symbols={p["symbol"] for p in st["positions"]},
                             open_count=len(st["positions"]), holdings={h["symbol"] for h in st["holdings"]}, tm=None,
                             now_hhmm=E.hhmm(now))
        why = [w for w in why if not w.startswith("outside the entry window") or E.hhmm(now) >= s["flat_by"]]
        if why:
            return {"placed": False, "reasons": why, "time_machine": tm["verdict"]}
        E.open_position(ctx.org_id, d, st, symbol=sym, name=x.name, side=side, quantity=qty, price=px, plan=plan,
                        tm=tm, when=K.now_iso(), why=f"manual paper trade on request; {tm['verdict']}")
        K.save(ctx.org_id, d, st)
        return {"placed": True, "symbol": sym, "side": side, "quantity": qty, "price": px, "stop": plan["stop"],
                "target": plan["target"], "time_machine": tm["verdict"], "cash": st["cash"],
                "note": "Simulated: no order reached a broker."}


@daytrade.tool(risk=Risk.MEDIUM, scope="write", timeout=180)
async def report(ctx: ToolContext, desk: str = "main") -> dict:
    """Write today's report now (it is also written automatically at the report time): result against the target,
    trades, the stocks to focus with their Time Machine odds and charts, the headlines behind them.

    Args:
        desk: Desk name (default "main").
    """
    d = _desk(desk)
    async with K.lock(ctx.org_id, d):
        st = K.load(ctx.org_id, d)
        rep = await E.write_report(ctx.org_id, d, st, X.now_ist())
    return rep


@daytrade.tool(risk=Risk.LOW, scope="read", timeout=30)
async def history(ctx: ToolContext, days: int = 10, desk: str = "main") -> dict:
    """Past trading days: P&L, target reached or not, trades won and lost, charges, and the report path for each,
    plus totals over the period.

    Args:
        days: How many recent days (1-120).
        desk: Desk name (default "main").
    """
    if not 1 <= days <= 120:
        raise ToolError("days must be between 1 and 120")
    d = _desk(desk)
    rows = K.results(ctx.org_id, d)[-days:]
    total = round(sum(r["pnl"] for r in rows), 2)
    return {"days": rows, "total_pnl": total, "days_target_hit": sum(1 for r in rows if r.get("target_hit")),
            "win_days": sum(1 for r in rows if r["pnl"] > 0), "loss_days": sum(1 for r in rows if r["pnl"] < 0)}
