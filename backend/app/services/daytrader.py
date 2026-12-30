"""The Day Trader engine: a paper intraday desk on live NSE prices, run by rules, not by a model.

After the user presses Start, every NSE trading day (IST):
  09:15         record the day's starting equity
  09:30         morning scan (after the opening range): the universe's opening ranges, volume and news → the stocks to
                focus → for each, the Time Machine on its breakout plan and the history of that rule, with a chart
  09:30-14:45   each finished 5-minute bar: a focus stock that closes beyond its opening range triggers → a fresh Time
                Machine on the exact plan at the live price → size → risk check → a simulated fill
  all session   open positions: stop before target (bar by bar and on the live quote), the daily profit target and
                the daily loss limit
  15:15         square off everything bought today (protected holdings are never sold)
  17:30         the daily report
Stop halts the engine and squares off open positions at the live price. Holidays are detected from the data: no
NIFTY bars by 09:30 means NSE is closed. A tick runs every TICK_SECONDS; every step is logged to the desk's activity.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, time, timedelta
from typing import Any

from app.tools.base import ToolError
from app.tools.builtin import _dt_data as X
from app.tools.builtin import _dt_desk as K
from app.tools.builtin import _dt_math as T
from app.tools.builtin import _fin_math as M

log = logging.getLogger("ren.daytrader")
TICK_SECONDS = 30
NEWS_CANDIDATES = 2  # news is fetched for focus_size x this many pre-ranked stocks
STALE_BARS = 2  # a breakout more than this many bars before the latest finished bar is too old to chase
_background: set[asyncio.Task] = set()


def hhmm(t: datetime) -> str:
    return t.strftime("%H:%M")


def _slot_ending(clock: str) -> int:
    """Index of the bar that ends at `clock` (HH:MM, IST): 15:15 → the 14:10-15:15 bar's slot (71)."""
    h, m = map(int, clock.split(":"))
    return max(0, min(X.SESSION_BARS - 1, (h * 60 + m - (9 * 60 + 15)) // X.BAR_MIN - 1))


def or_end(s: dict[str, Any]) -> str:
    m = 9 * 60 + 15 + s["or_minutes"]
    return f"{m // 60:02d}:{m % 60:02d}"


# ============================================================================ valuation
async def live_prices(symbols: list[str]) -> dict[str, dict[str, Any]]:
    if not symbols:
        return {}
    try:
        return await X.quotes(symbols)
    except ToolError:
        return {}


def position_value(p: dict[str, Any], price: float | None) -> float:
    """What closing the position would return to cash before charges (a short returns its margin plus its gain)."""
    px = price if price is not None else p["entry_price"]
    if p["side"] == "long":
        return p["quantity"] * px
    return p["quantity"] * (2 * p["entry_price"] - px)


def equity_of(st: dict[str, Any], q: dict[str, dict[str, Any]]) -> float:
    return st["cash"] + sum(position_value(p, (q.get(p["symbol"]) or {}).get("price")) for p in st["positions"])


# ============================================================================ trades
def _leg(value: float, action: str, c: dict[str, float] | None = None) -> float:
    """Charges on one order (the buy or the sell side of a round trip)."""
    return T.charges(value, 0.0, c)["total"] if action == "buy" else T.charges(0.0, value, c)["total"]


def open_position(org_id: str, desk: str, st: dict[str, Any], *, symbol: str, name: str | None, side: str,
                  quantity: int, price: float, plan: dict[str, Any], tm: dict[str, Any] | None, when: str,
                  why: str) -> dict[str, Any]:
    value = quantity * price
    cost = _leg(value, "buy" if side == "long" else "sell")
    st["cash"] = round(st["cash"] - value - cost, 2)
    tid = K.new_trade_id()
    pos = {"trade_id": tid, "symbol": symbol, "name": name, "side": side, "quantity": quantity, "entry_price": price,
           "entry_time": when, "stop": plan["stop"], "target": plan["target"], "entry_charges": cost,
           "risk_per_share": plan["risk_per_share"]}
    st["positions"].append(pos)
    rows = K.trades(org_id, desk)
    rows.append({"id": tid, "date": st["day"]["date"], "symbol": symbol, "name": name, "side": side,
                 "quantity": quantity, "entry_price": price, "entry_time": when, "stop": plan["stop"],
                 "target": plan["target"], "exit_price": None, "exit_time": None, "exit_reason": None, "pnl": None,
                 "charges": cost, "r_multiple": None, "status": "open",
                 "tm_verdict": (tm or {}).get("verdict"), "why": why})
    K.save_trades(org_id, desk, rows)
    st["day"]["trades"] += 1
    K.log(org_id, desk, st["day"]["date"], "buy" if side == "long" else "sell",
          f"{'Bought' if side == 'long' else 'Sold short'} {quantity} {symbol} at {price:,.2f} (stop {plan['stop']:,.2f}, "
          f"target {plan['target']:,.2f}): {why}", symbol)
    return pos


def close_position(org_id: str, desk: str, st: dict[str, Any], pos: dict[str, Any], price: float, reason: str,
                   when: str, note: str = "") -> dict[str, Any]:
    q, e = pos["quantity"], pos["entry_price"]
    exit_value = q * price
    cost = _leg(exit_value, "sell" if pos["side"] == "long" else "buy")
    gross = (price - e) * q if pos["side"] == "long" else (e - price) * q
    st["cash"] = round(st["cash"] + position_value(pos, price) - cost, 2)
    total_charges = round(pos.get("entry_charges", 0.0) + cost, 2)
    pnl = round(gross - total_charges, 2)
    r_mult = round(((price - e) if pos["side"] == "long" else (e - price)) / pos["risk_per_share"], 2) \
        if pos.get("risk_per_share") else None
    st["positions"] = [p for p in st["positions"] if p["trade_id"] != pos["trade_id"]]
    day = st["day"]
    day["realized_pnl"] = round(day["realized_pnl"] + pnl, 2)
    day["charges"] = round(day["charges"] + total_charges, 2)
    day["wins" if pnl > 0 else "losses"] += 1
    rows = K.trades(org_id, desk)
    for r in rows:
        if r["id"] == pos["trade_id"]:
            r.update(exit_price=price, exit_time=when, exit_reason=reason, pnl=pnl, charges=total_charges,
                     r_multiple=r_mult, status="closed")
    K.save_trades(org_id, desk, rows)
    K.log(org_id, desk, day["date"], "sell" if pos["side"] == "long" else "buy",
          f"Closed {q} {pos['symbol']} at {price:,.2f} ({reason.replace('_', ' ')}{note}): P&L {pnl:+,.2f} "
          f"after {total_charges:,.2f} charges, {r_mult:+.2f}R" if r_mult is not None else
          f"Closed {q} {pos['symbol']} at {price:,.2f} ({reason}): P&L {pnl:+,.2f}", pos["symbol"])
    return {"pnl": pnl, "charges": total_charges, "r_multiple": r_mult}


async def square_off(org_id: str, desk: str, st: dict[str, Any], reason: str) -> int:
    """Close every open position at the live price (less slippage). Returns how many were closed."""
    if not st["positions"]:
        return 0
    q = await live_prices([p["symbol"] for p in st["positions"]])
    n = 0
    for p in list(st["positions"]):
        quote = q.get(p["symbol"])
        if not quote:
            K.log(org_id, st["desk"], st["day"]["date"], "error", f"No live price for {p['symbol']}: still open",
                  p["symbol"])
            continue
        px = T.fill(quote["price"], "sell" if p["side"] == "long" else "buy", st["settings"]["slippage_bps"])
        close_position(org_id, desk, st, p, px, reason, K.now_iso(), f", live {quote['price']:,.2f}")
        n += 1
    return n


# ============================================================================ the morning scan
async def scan(org_id: str, desk: str, st: dict[str, Any], now: datetime, *, charts: bool = True) -> dict[str, Any]:
    """Rank the universe, then run the Time Machine and the history replay for each stock to focus on."""
    s = st["settings"]
    or_n = s["or_minutes"] // X.BAR_MIN
    day_iso = now.date().isoformat()
    universe = list(dict.fromkeys((await X.nifty50() if s["universe"] == "NIFTY50" else []) + s["watchlist"]))
    if not universe:
        raise ToolError("the universe is empty: set universe to NIFTY50 or add tickers to the watchlist")
    data = await X.gather_intraday(universe)
    missing = [u for u in universe if u not in data]
    names = await X.company_names(list(data))
    sessions = sorted({d for x in data.values() for d in x.sessions})
    session = day_iso if any(day_iso in x.sessions for x in data.values()) else (sessions[-1] if sessions else day_iso)
    quotes = await live_prices(list(data))
    rows = []
    for sym, x in data.items():
        bars = x.today(session)
        pool_days = x.full_days(session)
        if not bars or len(pool_days) < 20:
            continue
        q = quotes.get(sym) or {}
        sc = T.focus_score(today=bars, pool_days=pool_days, or_n=or_n, price=q.get("price") or x.price,
                           prev_close=q.get("prev_close") or x.prev_close, news=[], allow_short=s["allow_short"])
        rows.append((sym, x, sc))
    rows.sort(key=lambda r: -r[2]["score"])
    pre = rows[: s["focus_size"] * NEWS_CANDIDATES]
    news = await asyncio.gather(*(X.headlines(sym, names.get(sym) or x.name, hours=24) for sym, x, _ in pre))
    ranked = []
    for (sym, x, _), items in zip(pre, news):
        q = quotes.get(sym) or {}
        sc = T.focus_score(today=x.today(session), pool_days=x.full_days(session), or_n=or_n,
                           price=q.get("price") or x.price, prev_close=q.get("prev_close") or x.prev_close,
                           news=items, allow_short=s["allow_short"])
        ranked.append((sym, x, sc, items, q))
    ranked.sort(key=lambda r: -r[2]["score"])
    focus = []
    ddir = K.day_dir(org_id, desk, day_iso)
    last = _slot_ending(s["flat_by"])
    for rank, (sym, x, sc, items, q) in enumerate(ranked[: s["focus_size"]], start=1):
        item = {"symbol": sym, "name": names.get(sym) or x.name, "rank": rank, "score": sc["score"],
                "reasons": sc["reasons"], "last_price": q.get("price") or x.price, "change_pct": sc.get("change_pct"),
                "or_high": sc["or_high"], "or_low": sc["or_low"],
                "news": {"count": len(items), "tags": sorted({t for n in items for t in n["tags"]}),
                         "latest": {k: items[0].get(k) for k in ("title", "source", "time", "link")} if items else None,
                         "items": items[:5]},
                "status": "watching", "skip_reason": None, "tm": None, "chart": None, "history": None,
                "side": "short" if sc.get("breakout") == "down" else "long", "acted_slot": None}
        bars = x.today(session)
        try:
            await analyse(item, x, bars, session, s, or_n, last, now, ddir if charts else None, org_id, desk, day_iso)
        except (T.PlanError, M.FinMathError) as e:
            item.update(status="no_setup", skip_reason=str(e))
        focus.append(item)
    complete = sum(1 for x in data.values() if T.opening_range(x.today(session), or_n) is not None)
    doc = {"date": day_iso, "session": session, "scanned_at": K.now_iso(), "universe": len(universe),
           "loaded": len(data), "complete_ranges": complete, "missing": missing, "focus": focus, "focus_chart": None}
    if charts and focus:
        from app.tools.builtin import _dt_charts as C

        path = ddir / "focus.png"
        await asyncio.to_thread(C.focus_chart, path, focus, f"Stocks to focus · {session}")
        doc["focus_chart"] = K.vpath(org_id, desk, "days", day_iso, "focus.png")
    K.save_focus(org_id, desk, day_iso, doc)
    picked = ", ".join(f"{f['symbol']} ({f['score']:.0f})" for f in focus) or "none (not enough data)"
    K.log(org_id, desk, day_iso, "scan",
          f"Scanned {len(data)} of {len(universe)} stocks for session {session}; focus: {picked}")
    return doc


async def analyse(item: dict[str, Any], x: X.Intraday, bars: list[X.Bar], session: str, s: dict[str, Any], or_n: int,
                  last: int, now: datetime, ddir, org_id: str, desk: str, day_iso: str) -> None:
    """The Time Machine on the stock's breakout plan from now, the history of that rule, and the fan chart."""
    rng = T.opening_range(bars, or_n)
    if rng is None:
        raise T.PlanError("the opening range is not complete yet")
    oh, ol = rng
    side = item["side"]
    k = T.orb_trigger(bars, or_n, last, side)
    if k is not None:
        entry, from_slot = bars[k].c, k
        item["status"] = "triggered"
    else:
        entry, from_slot = (oh if side == "long" else ol), bars[-1].slot
    if from_slot >= last:
        raise T.PlanError(f"no bars left before the {s['flat_by']} flat-by time")
    plan = T.make_plan(round(entry, 2), side, s["stop_rule"], oh, ol, T.atr(bars), s["target_r"])
    pool_days = x.full_days(session)
    tm = await asyncio.to_thread(T.simulate, T.build_pool(pool_days), plan["entry"], plan["stop"], plan["target"],
                                 from_slot, last, replays=s["replays"], seed=s["seed"], side=side)
    hist = T.history_replay(pool_days, or_n, s["stop_rule"], s["target_r"], last, side)
    item["tm"] = {"entry": plan["entry"], "stop": plan["stop"], "target": plan["target"], "p_target": tm["p_target"],
                  "p_stop": tm["p_stop"], "p_neither": tm["p_neither"], "avg_R": tm["avg_R"], "verdict": tm["verdict"],
                  "notes": tm["notes"], "history": T.history_line(hist), "seed": tm["seed"], "replays": tm["replays"],
                  "from": tm["from"], "until": tm["until"], "pool_sessions": tm["pool_sessions"],
                  "planned": k is None}
    item["history"] = {k2: hist[k2] for k2 in ("sessions", "triggered", "target", "stop", "flat_by", "avg_R")}
    if ddir is not None:
        from app.tools.builtin import _dt_charts as C

        name = f"tm-{item['symbol']}.png"
        what = "breakout entry" if k is not None else f"if it breaks {'above' if side == 'long' else 'below'} {entry:,.2f}"
        await asyncio.to_thread(
            C.tm_chart, ddir / name, tm, plan, f"Time Machine · {item['symbol']} ({what})",
            f"{tm['replays']:,} replays from {tm['from']} to {tm['until']} IST, seed {tm['seed']}: target first "
            f"{100 * tm['p_target']:.1f} %, stop first {100 * tm['p_stop']:.1f} %, avg R {tm['avg_R']:+.2f}")
        item["chart"] = K.vpath(org_id, desk, "days", day_iso, name)


# ============================================================================ entries and exits
async def check_entries(org_id: str, desk: str, st: dict[str, Any], now: datetime) -> None:
    s = st["settings"]
    day = st["day"]
    doc = K.focus(org_id, desk, day["date"])
    focus = doc.get("focus") or []
    watch = [f for f in focus if f["status"] in ("watching", "triggered") and f.get("acted_slot") is None]
    if not watch:
        return
    or_n = s["or_minutes"] // X.BAR_MIN
    entry_last = _slot_ending(s["entry_end"])
    last = _slot_ending(s["flat_by"])
    data = await X.gather_intraday([f["symbol"] for f in watch])
    holdings = {h["symbol"] for h in st["holdings"]}
    changed = False
    for f in watch:
        x = data.get(f["symbol"])
        bars = x.today(day["date"]) if x else []
        k = T.orb_trigger(bars, or_n, entry_last, f["side"]) if bars else None
        if k is None:
            continue
        changed = True
        f["acted_slot"] = bars[k].slot
        if bars[-1].slot - bars[k].slot > STALE_BARS:  # e.g. the desk was started long after the breakout
            f.update(status="skipped", skip_reason=f"the breakout at {X.slot_close(bars[k].slot)} is stale: more than "
                                                   f"{STALE_BARS * X.BAR_MIN} minutes ago")
            K.log(org_id, desk, day["date"], "skip", f"{f['symbol']}: {f['skip_reason']}", f["symbol"])
            continue
        q = (await live_prices([f["symbol"]])).get(f["symbol"])
        if not q:
            f.update(status="skipped", skip_reason="no live price")
            continue
        action = "buy" if f["side"] == "long" else "sell"
        px = T.fill(q["price"], action, s["slippage_bps"])
        oh, ol = T.opening_range(bars, or_n)
        try:
            plan = T.make_plan(px, f["side"], s["stop_rule"], oh, ol, T.atr(bars[: k + 1]), s["target_r"])
            tm = await asyncio.to_thread(T.simulate, T.build_pool(x.full_days(day["date"])), px, plan["stop"],
                                         plan["target"], bars[-1].slot, last, replays=s["replays"], seed=s["seed"],
                                         side=f["side"])
        except (T.PlanError, M.FinMathError) as e:
            f.update(status="skipped", skip_reason=str(e))
            K.log(org_id, desk, day["date"], "skip", f"{f['symbol']} triggered but no trade: {e}", f["symbol"])
            continue
        quotes = await live_prices([p["symbol"] for p in st["positions"]])
        equity = equity_of(st, quotes)
        sz = T.size(equity, st["cash"], px, plan["risk_per_share"], s)
        why = T.entry_checks(s, day, symbol=f["symbol"], side=f["side"], quantity=sz["quantity"], value=sz["value"],
                             cash=st["cash"], equity=equity, open_symbols={p["symbol"] for p in st["positions"]},
                             open_count=len(st["positions"]), holdings=holdings, tm=tm, now_hhmm=hhmm(now))
        f["tm"] = {**(f.get("tm") or {}), "entry": plan["entry"], "stop": plan["stop"], "target": plan["target"],
                   "p_target": tm["p_target"], "p_stop": tm["p_stop"], "p_neither": tm["p_neither"],
                   "avg_R": tm["avg_R"], "verdict": tm["verdict"], "planned": False}
        if why:
            f.update(status="skipped", skip_reason="; ".join(why))
            K.log(org_id, desk, day["date"], "skip",
                  f"{f['symbol']} closed beyond its opening range at {X.slot_close(bars[k].slot)} but no trade: "
                  + "; ".join(why), f["symbol"])
            continue
        open_position(org_id, desk, st, symbol=f["symbol"], name=f.get("name"), side=f["side"],
                      quantity=sz["quantity"], price=px, plan=plan, tm=tm, when=K.now_iso(),
                      why=(f"opening-range breakout at {X.slot_close(bars[k].slot)} (live {q['price']:,.2f} at "
                           f"{(q.get('time') or '')[11:19]} IST); {tm['verdict']} Sized by {sz['binding'].replace('_', ' ')}"))
        f["status"] = "traded"
    if changed:
        K.save_focus(org_id, desk, day["date"], doc)


async def manage_positions(org_id: str, desk: str, st: dict[str, Any], now: datetime) -> None:
    """Stops and targets, bar by bar since the entry (stop first) and on the live quote."""
    if not st["positions"]:
        return
    s = st["settings"]
    q = await live_prices([p["symbol"] for p in st["positions"]])
    data = await X.gather_intraday([p["symbol"] for p in st["positions"]])
    for p in list(st["positions"]):
        long = p["side"] == "long"
        entry_t = datetime.fromisoformat(p["entry_time"]).astimezone(X.IST)
        bars = [b for b in (data[p["symbol"]].today(st["day"]["date"]) if p["symbol"] in data else [])
                if X.at(entry_t.date(), X.slot_time(b.slot)) >= entry_t]
        hit, px = None, None
        for b in bars:  # each finished bar after the entry: the stop is checked first (the conservative call)
            if (b.l <= p["stop"]) if long else (b.h >= p["stop"]):
                hit, px = "stop", (min(p["stop"], b.o) if long else max(p["stop"], b.o))  # a gap fills worse
                break
            if (b.h >= p["target"]) if long else (b.l <= p["target"]):
                hit, px = "target", p["target"]
                break
        live = (q.get(p["symbol"]) or {}).get("price")
        if hit is None and live is not None:
            if (live <= p["stop"]) if long else (live >= p["stop"]):
                hit, px = "stop", live
            elif (live >= p["target"]) if long else (live <= p["target"]):
                hit, px = "target", live
        if hit:
            close_position(org_id, desk, st, p, T.fill(px, "sell" if long else "buy", s["slippage_bps"]), hit,
                           K.now_iso())


async def daily_limits(org_id: str, desk: str, st: dict[str, Any]) -> None:
    """Book profits at the daily target; cut everything at the daily loss limit."""
    day, s = st["day"], st["settings"]
    if day["start_equity"] is None or day["target_hit"] or day["loss_limit_hit"]:
        return
    q = await live_prices([p["symbol"] for p in st["positions"]])
    pnl = equity_of(st, q) - day["start_equity"]
    if pnl >= day["start_equity"] * s["target_profit_pct"] / 100:
        day["target_hit"] = True
        n = await square_off(org_id, desk, st, "daily_target")
        K.log(org_id, desk, day["date"], "risk", f"Daily target of {s['target_profit_pct']:g} % reached "
              f"({pnl:+,.2f}): closed {n} position(s), no new entries today")
    elif pnl <= -day["start_equity"] * s["max_daily_loss_pct"] / 100:
        day["loss_limit_hit"] = True
        n = await square_off(org_id, desk, st, "loss_limit")
        K.log(org_id, desk, day["date"], "risk", f"Daily loss limit of {s['max_daily_loss_pct']:g} % hit "
              f"({pnl:+,.2f}): closed {n} position(s), no new entries today")


# ============================================================================ the tick
async def roll_day(org_id: str, desk: str, st: dict[str, Any], today: str) -> None:
    if st["positions"]:  # the engine was down at the flat-by time: close yesterday's positions now
        await square_off(org_id, desk, st, "flat_by")
    st["day"] = K.new_day(today)


async def tick(org_id: str, desk: str, now: datetime | None = None) -> dict[str, Any] | None:
    """One engine step for a running desk."""
    now = now or X.now_ist()
    today, t = now.date().isoformat(), hhmm(now)
    async with K.lock(org_id, desk):
        st = K.load(org_id, desk)
        if not st["running"]:
            return None
        s = st["settings"]
        if st["day"].get("date") != today:
            await roll_day(org_id, desk, st, today)
        day = st["day"]
        if now.weekday() >= 5:
            day["trading_day"] = False
        elif day["trading_day"] is None and t >= "09:30":
            day["trading_day"] = await X.trading_day(now.date(), now)
            if day["trading_day"] is False:
                K.log(org_id, desk, today, "info", "NSE printed no bars by 09:30: a market holiday, no trading today")
        if day["trading_day"] is False or t < "09:15" or day.get("joined_late"):
            K.save(org_id, desk, st)
            return st
        if day["start_equity"] is None:
            day["start_equity"] = round(equity_of(st, await live_prices([p["symbol"] for p in st["positions"]])), 2)
            K.log(org_id, desk, today, "info", f"Session started: equity {day['start_equity']:,.2f}, target "
                  f"{s['target_profit_pct']:g} % ({day['start_equity'] * s['target_profit_pct'] / 100:,.2f}), loss "
                  f"limit {s['max_daily_loss_pct']:g} %")
        if not day["scan_done"] and or_end(s) <= t < s["entry_end"]:
            # Yahoo publishes a bar a little after it closes: scan once most opening ranges are complete (or give
            # up waiting ten minutes after the range ends)
            late = hhmm(at_ist(now.date(), or_end(s)) + timedelta(minutes=10)) <= t
            try:
                doc = await scan(org_id, desk, st, now)
                if doc["loaded"] and doc["complete_ranges"] < doc["loaded"] / 2 and not late:
                    K.log(org_id, desk, today, "info", f"Only {doc['complete_ranges']} of {doc['loaded']} opening "
                          "ranges are complete in the data yet: scanning again next tick")
                else:
                    day["scan_done"], day["scan_at"] = True, K.now_iso()
            except ToolError as e:
                K.log(org_id, desk, today, "error", f"Morning scan failed: {e}")
                day["scan_done"] = late
        if t < s["flat_by"]:
            await manage_positions(org_id, desk, st, now)
            await daily_limits(org_id, desk, st)
            if day["scan_done"] and not (day["target_hit"] or day["loss_limit_hit"]) and t < s["entry_end"]:
                await check_entries(org_id, desk, st, now)
        elif not day["squared_off"]:
            n = await square_off(org_id, desk, st, "flat_by")
            day["squared_off"] = True
            K.log(org_id, desk, today, "info", f"Flat by {s['flat_by']}: squared off {n} position(s)")
        if t < "15:31":
            q = await live_prices([p["symbol"] for p in st["positions"]])
            eq = round(equity_of(st, q), 2)
            curve = day["equity_curve"]
            if not curve or curve[-1]["equity"] != eq or len(curve) % 10 == 0:
                curve.append({"time": K.now_iso(), "equity": eq})
        if t >= s["report_at"] and not day["report_done"]:
            try:
                await write_report(org_id, desk, st, now)
            except Exception:  # noqa: BLE001 — a report failure must not stop the desk
                log.exception("day trader report failed")
                K.log(org_id, desk, today, "error", "The daily report could not be written")
            day["report_done"] = True
        K.save(org_id, desk, st)
        return st


async def tick_all() -> None:
    for org_id, desk in K.running_desks():
        try:
            await tick(org_id, desk)
        except Exception:  # noqa: BLE001 — one desk's failure must not stop the others
            log.exception("day trader tick failed for %s/%s", org_id, desk)


async def daytrader_loop() -> None:
    while True:
        try:
            await tick_all()
        except Exception:  # noqa: BLE001
            log.exception("day trader loop")
        await asyncio.sleep(TICK_SECONDS)


# ============================================================================ start / stop / fund
async def start(org_id: str, desk: str) -> dict[str, Any]:
    async with K.lock(org_id, desk):
        st = K.load(org_id, desk)
        if st["cash"] <= 0 and not st["positions"]:
            raise ToolError("fund the simulation wallet first")
        if not st["running"]:
            st.update(running=True, started_at=K.now_iso(), stopped_at=None)
            now = X.now_ist()
            today = now.date().isoformat()
            if st["day"].get("date") != today:
                st["day"] = K.new_day(today)
            if now.weekday() < 5 and hhmm(now) >= st["settings"]["entry_end"] and not st["day"]["trades"]:
                st["day"]["joined_late"] = True  # today's entry window is over: start with the next session
            K.log(org_id, desk, today, "info", "Started by the user: the desk trades every NSE session until stopped"
                  + (" (today's entry window is over, so from the next session)" if st["day"].get("joined_late")
                     else ""))
        K.save(org_id, desk, st)
    job = asyncio.create_task(tick(org_id, desk))  # the first step (maybe a full scan) runs without holding the caller
    _background.add(job)
    job.add_done_callback(_background.discard)
    return st


async def stop(org_id: str, desk: str, square: bool = True) -> dict[str, Any]:
    async with K.lock(org_id, desk):
        st = K.load(org_id, desk)
        today = X.now_ist().date().isoformat()
        n = await square_off(org_id, desk, st, "stopped") if square else 0
        st.update(running=False, stopped_at=K.now_iso())
        K.log(org_id, desk, st["day"].get("date") or today, "info",
              f"Stopped by the user{f': squared off {n} position(s)' if n else ''}")
        K.save(org_id, desk, st)
        return st


# ============================================================================ the desk view (API and tools)
def phase(st: dict[str, Any], now: datetime) -> str:
    s, day, t = st["settings"], st["day"], hhmm(now)
    if not st["running"]:
        return "stopped"
    if now.weekday() >= 5:
        return "weekend"
    if day.get("date") == now.date().isoformat() and day.get("trading_day") is False:
        return "holiday"
    if t < "09:15":
        return "pre_open"
    if t < or_end(s):
        return "opening_range"
    if t < s["flat_by"]:
        return "trading"
    if t < "15:30":
        return "squared_off"
    if t < s["report_at"]:
        return "post_market"
    return "closed"


def status_line(st: dict[str, Any], ph: str, pnl: float, target_amt: float) -> str:
    s, day = st["settings"], st["day"]
    if not st["cash"] and not st["positions"]:
        return "Fund the simulation wallet to begin."
    if ph == "stopped":
        return "Stopped. Press Start to trade from the next session (09:30-15:15 IST, report at " + s["report_at"] + ")."
    if ph == "weekend":
        return "Weekend: NSE is closed. The desk resumes on the next trading day."
    if ph == "holiday":
        return "Market holiday: NSE printed no bars today."
    if day.get("joined_late") and day.get("date") == X.now_ist().date().isoformat():
        return "Running. Started after today's entry window, so it trades from the next NSE session (09:15 IST)."
    if ph == "pre_open":
        return "Waiting for the 09:15 open; the opening range forms until " + or_end(s) + "."
    if ph == "opening_range":
        return "Opening range forming until " + or_end(s) + "; the scan runs then."
    if day.get("target_hit"):
        return f"Done for the day: the {s['target_profit_pct']:g} % target was reached ({pnl:+,.2f})."
    if day.get("loss_limit_hit"):
        return f"Done for the day: the {s['max_daily_loss_pct']:g} % loss limit was hit ({pnl:+,.2f})."
    if ph == "trading":
        return (f"Trading: {len(st['positions'])} open position(s), today {pnl:+,.2f} of a {target_amt:,.2f} target "
                f"({s['target_profit_pct']:g} %).")
    if ph == "squared_off":
        return f"Flat since {s['flat_by']}: today {pnl:+,.2f}. Report at {s['report_at']}."
    if ph == "post_market":
        return f"Market closed: today {pnl:+,.2f}. Report at {s['report_at']}."
    return f"Session over: today {pnl:+,.2f}."


async def view(org_id: str, desk: str) -> dict[str, Any]:
    st = K.load(org_id, desk)
    now = X.now_ist()
    s, day = st["settings"], st["day"]
    today = now.date().isoformat()
    syms = [p["symbol"] for p in st["positions"]] + [h["symbol"] for h in st["holdings"]]
    q = await live_prices(syms)
    positions = []
    for p in st["positions"]:
        quote = q.get(p["symbol"]) or {}
        px = quote.get("price")
        upnl = None if px is None else round(((px - p["entry_price"]) if p["side"] == "long"
                                              else (p["entry_price"] - px)) * p["quantity"], 2)
        positions.append({**{k: p[k] for k in ("symbol", "name", "side", "quantity", "entry_price", "entry_time",
                                                "stop", "target", "trade_id")},
                          "last_price": px, "last_time": quote.get("time"),
                          "value": round(p["quantity"] * px, 2) if px else None, "unrealized_pnl": upnl,
                          "unrealized_pct": round(100 * upnl / (p["entry_price"] * p["quantity"]), 2) if upnl is not None else None})
    holdings = []
    for h in st["holdings"]:
        px = (q.get(h["symbol"]) or {}).get("price")
        holdings.append({**h, "last_price": px, "value": round(px * h["quantity"], 2) if px else None,
                         "protected": s["protect_holdings"]})
    equity = round(equity_of(st, q), 2)
    is_today = day.get("date") == today
    start_eq = day.get("start_equity") if is_today else None
    unreal = sum(p["unrealized_pnl"] or 0 for p in positions)
    pnl = round((equity - start_eq) if start_eq else 0.0, 2)
    base = start_eq or equity or 1.0
    target_amt = round(base * s["target_profit_pct"] / 100, 2)
    ph = phase(st, now)
    trades_today = [t for t in K.trades(org_id, desk) if t.get("date") == today]
    fdoc = K.focus(org_id, desk, today)  # today's scan, whether the engine ran it or the user asked for it
    focus = [{k: v for k, v in f.items() if k not in ("acted_slot",)} for f in fdoc.get("focus") or []]
    hold_val = round(sum(h["value"] or 0 for h in holdings), 2)
    results = K.results(org_id, desk)
    return {
        "desk": st["desk"], "exists": bool(st.get("funded_at")), "running": st["running"],
        "started_at": st["started_at"], "stopped_at": st["stopped_at"], "settings": s,
        "wallet": {"cash": round(st["cash"], 2), "equity": equity,
                   "positions_value": round(sum(p["value"] or 0 for p in positions), 2), "holdings_value": hold_val,
                   "start_capital": st["start_capital"], "total_pnl": round(equity - st["start_capital"], 2),
                   "total_pnl_pct": round(100 * (equity / st["start_capital"] - 1), 2) if st["start_capital"] else 0.0,
                   "currency": "INR"},
        "today": {"date": today, "phase": ph, "status_line": status_line(st, ph, pnl, target_amt),
                  "trading_day": day.get("trading_day") if is_today else None, "start_equity": start_eq,
                  "realized_pnl": day["realized_pnl"] if is_today else 0.0, "unrealized_pnl": round(unreal, 2),
                  "charges": day["charges"] if is_today else 0.0, "pnl": pnl,
                  "pnl_pct": round(100 * pnl / base, 2) if start_eq else 0.0, "target_pct": s["target_profit_pct"],
                  "target_amount": target_amt, "target_progress": round(pnl / target_amt, 4) if target_amt else 0.0,
                  "target_hit": bool(is_today and day["target_hit"]),
                  "loss_limit_hit": bool(is_today and day["loss_limit_hit"]),
                  "trades": day["trades"] if is_today else 0, "wins": day["wins"] if is_today else 0,
                  "losses": day["losses"] if is_today else 0},
        "positions": positions, "holdings": holdings,
        "trades": sorted(trades_today, key=lambda r: r["entry_time"], reverse=True),
        "focus": focus, "focus_chart": fdoc.get("focus_chart"),
        "scan": {k: fdoc.get(k) for k in ("session", "scanned_at", "universe", "loaded", "missing")} if fdoc.get("scanned_at") else None,
        "activity": list(reversed(K.activity(org_id, desk, today)))[:200],
        "reports": [{"date": r["date"], "markdown": r["report"], "pnl": r["pnl"], "pnl_pct": r["pnl_pct"],
                     "trades": r["trades"], "charts": r.get("charts", [])} for r in reversed(results) if r.get("report")],
        "equity_curve": day["equity_curve"] if is_today else [],
        "market": {"now_ist": now.isoformat(), "open": "09:15", "close": "15:30",
                   "source": "Yahoo Finance live quotes and 5-minute bars (free, unofficial, can lag)"},
        "disclaimer": K.DISCLAIMER,
    }


# ============================================================================ the daily report
async def write_report(org_id: str, desk: str, st: dict[str, Any], now: datetime) -> dict[str, Any]:
    from app.tools.builtin import _dt_charts as C
    from app.tools.builtin import _office as O

    s, day = st["settings"], st["day"]
    date_iso = day.get("date") or now.date().isoformat()
    rows = [t for t in K.trades(org_id, desk) if t.get("date") == date_iso]
    fdoc = K.focus(org_id, desk, date_iso)
    focus = fdoc.get("focus") or []
    q = await live_prices([p["symbol"] for p in st["positions"]])
    end_eq = round(equity_of(st, q), 2)
    start_eq = day.get("start_equity") or end_eq
    pnl = round(end_eq - start_eq, 2)
    target_amt = round(start_eq * s["target_profit_pct"] / 100, 2)
    loss_amt = round(start_eq * s["max_daily_loss_pct"] / 100, 2)
    ddir = K.day_dir(org_id, desk, date_iso)
    charts = []
    if day.get("equity_curve"):
        await asyncio.to_thread(C.equity_chart, ddir / "equity.png", day["equity_curve"], start_eq, target_amt,
                                loss_amt, f"Simulated equity · {date_iso}")
        charts.append(K.vpath(org_id, desk, "days", date_iso, "equity.png"))
    if fdoc.get("focus_chart"):
        charts.append(fdoc["focus_chart"])
    closed = [t for t in rows if t["status"] == "closed"]
    wins = sum(1 for t in closed if (t["pnl"] or 0) > 0)
    L = [f"# Day Trader report — {date_iso}", "",
         "Simulation with live NSE prices: no order reached a broker.", "",
         "## Result", "",
         O.md_table(["", ""], [
             ["Starting equity", f"₹{start_eq:,.2f}"], ["Ending equity", f"₹{end_eq:,.2f}"],
             ["P&L", f"₹{pnl:+,.2f} ({100 * pnl / start_eq:+.2f} %)" if start_eq else f"₹{pnl:+,.2f}"],
             ["Target", f"{s['target_profit_pct']:g} % (₹{target_amt:,.2f}) — {'reached' if day.get('target_hit') else 'not reached'}"],
             ["Loss limit", f"{s['max_daily_loss_pct']:g} % (₹{loss_amt:,.2f}) — {'hit' if day.get('loss_limit_hit') else 'not hit'}"],
             ["Trades", f"{len(rows)} ({wins} won, {len(closed) - wins} lost)"],
             ["Charges (estimated)", f"₹{day.get('charges', 0):,.2f}"],
         ]), ""]
    if charts and day.get("equity_curve"):
        L += [f"![Equity]({charts[0]})", ""]
    L += ["## Trades", ""]
    if rows:
        L += [O.md_table(["Symbol", "Side", "Qty", "Entry", "Exit", "Why out", "P&L", "R", "Time Machine at entry"],
                         [[t["symbol"], t["side"], t["quantity"], f"{t['entry_price']:,.2f} ({t['entry_time'][11:16]} UTC)",
                           f"{t['exit_price']:,.2f}" if t["exit_price"] else "open", t["exit_reason"] or "",
                           f"{t['pnl']:+,.2f}" if t["pnl"] is not None else "", t["r_multiple"] or "",
                           t.get("tm_verdict") or ""] for t in rows]), ""]
    else:
        L += ["No trades: no focus stock both triggered and passed the Time Machine and the risk check.", ""]
    L += ["## Stocks to focus", ""]
    if fdoc.get("focus_chart"):
        L += [f"![Stocks to focus]({fdoc['focus_chart']})", ""]
    if focus:
        L += [O.md_table(["#", "Symbol", "Score", "Status", "Why in focus", "Time Machine", "News"],
                         [[f["rank"], f["symbol"], f["score"], f["status"] + (f" — {f['skip_reason']}" if f.get("skip_reason") else ""),
                           "; ".join(f["reasons"]),
                           (f"target first {100 * f['tm']['p_target']:.1f} %, stop first {100 * f['tm']['p_stop']:.1f} %, "
                            f"avg R {f['tm']['avg_R']:+.2f}") if f.get("tm") else "",
                           ", ".join(f["news"]["tags"]) or (f"{f['news']['count']} headline(s)" if f["news"]["count"] else "")]
                          for f in focus]), ""]
        L += ["## Time Machine charts", ""]
        for f in focus:
            if f.get("chart"):
                charts.append(f["chart"])
                L += [f"### {f['symbol']}", "", f"{f['tm']['verdict']} {f['tm'].get('history') or ''}", "",
                      f"![{f['symbol']}]({f['chart']})", ""]
        heads = [(f["symbol"], n) for f in focus for n in f["news"].get("items", [])]
        if heads:
            L += ["## Headlines behind the focus list", ""]
            L += [f"- **{sym}** {n['time'][:16].replace('T', ' ') if n.get('time') else ''} — {n['title']}"
                  f"{' (' + n['source'] + ')' if n.get('source') else ''}{' · ' + ', '.join(n['tags']) if n['tags'] else ''}"
                  for sym, n in heads[:30]]
            L.append("")
    else:
        L += ["No scan ran this day.", ""]
    L += ["## Method", "",
          (f"Universe {s['universe']}{' + watchlist' if s['watchlist'] else ''}; opening range {s['or_minutes']} minutes; "
           f"entry on the first 5-minute close beyond it between {s['entry_start']} and {s['entry_end']}; stop "
           f"{s['stop_rule'].replace('_', ' ')}, target {s['target_r']:g}R; flat by {s['flat_by']}. A trade needs the "
           f"Time Machine's average R above {s['min_avg_r']:g} and not leaning toward the stop ({s['replays']:,} replays, "
           f"seed {s['seed']}). Size: the smallest of {s['risk_per_trade_pct']:g} % of equity at risk, "
           f"{s['max_position_pct']:g} % of equity per position, and the cash. Fills: live price ± {s['slippage_bps']:g} bps, "
           "Groww's published intraday charges (estimates)."), "", K.DISCLAIMER, ""]
    md = "\n".join(L)
    path = K.desk_root(org_id, desk) / "reports" / f"{date_iso}-day-trader-report.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(md, encoding="utf-8")
    rep = {"date": date_iso, "report": K.vpath(org_id, desk, "reports", path.name), "start_equity": start_eq,
           "end_equity": end_eq, "pnl": pnl, "pnl_pct": round(100 * pnl / start_eq, 2) if start_eq else 0.0,
           "trades": len(rows), "wins": wins, "losses": len(closed) - wins, "target_hit": bool(day.get("target_hit")),
           "loss_limit_hit": bool(day.get("loss_limit_hit")), "charges": day.get("charges", 0.0), "charts": charts}
    K.save_result(org_id, desk, rep)
    K.log(org_id, desk, date_iso, "report", f"Daily report written: P&L {pnl:+,.2f} over {len(rows)} trade(s)")
    return rep


def ist_today() -> date:
    return X.now_ist().date()


def at_ist(d: date, clock: str) -> datetime:
    h, m = map(int, clock.split(":"))
    return datetime.combine(d, time(h, m), X.IST)
