"""Day Trader math: pure functions, no I/O and no clock (leading underscore → not a tool module).

Adapted (copied and changed, never imported) from day-trader-skill (MIT License, Copyright (c) 2026 Jake
Schincariol):
- trader-scanner/scan.py and trader-entry/entry.py: the opening-range breakout — the range is the first `or_minutes`
  of the session, a trigger is the first finished 5-minute bar to CLOSE beyond it.
- trader-exit/exit.py: the stop rules (range midpoint, range low, ATR) with a stop rounded away from the entry, the
  R-multiple target, and the refusal of a stop tighter than 0.05 % of the price.
- trader-timemachine/timemachine.py: the Time Machine — every past full session's bars as (open, high, low, close) /
  previous close, pooled by time of day (± `window` bars); a replay draws one past bar per remaining slot, scales it
  onto the running price, checks the stop before the target, and ends at the flat-by bar; plus the history replay
  of the same rule on every past session. Changed: NSE's 75-bar session, numpy-vectorised draws (same seed, same
  numbers; not the reel's exact random stream), and the stop/target walk shared with the Fund Manager's engine.
- trader-budget/size.py and trader-risk/check.py: shares = the floor of the smallest of max loss / risk, the
  position cap and the cash; every entry checked against explicit limits with the reasons spelled out.
New here: Groww's published intraday charges, the focus score, the protected-holdings rule.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from app.tools.builtin import _fin_math as M
from app.tools.builtin._dt_data import SESSION_BARS, Bar, slot_close

MIN_RISK_PCT = 0.05  # a stop closer than 0.05 % of the price is inside the spread's noise (trader-exit)
ATR_BARS = 14


class PlanError(ValueError):
    pass


# ============================================================================ opening range and triggers
def opening_range(bars: list[Bar], n: int) -> tuple[float, float] | None:
    """(high, low) of the first n bars of a session, or None until all n have finished."""
    if len(bars) < n or [b.slot for b in bars[:n]] != list(range(n)):
        return None
    return max(b.h for b in bars[:n]), min(b.l for b in bars[:n])


def orb_trigger(bars: list[Bar], n: int, last_slot: int, side: str = "long") -> int | None:
    """Index of the first finished bar after the range (up to `last_slot`) to close beyond it, else None."""
    rng = opening_range(bars, n)
    if rng is None:
        return None
    oh, ol = rng
    for i, b in enumerate(bars[n:], start=n):
        if b.slot > last_slot:
            break
        if (b.c > oh) if side == "long" else (b.c < ol):
            return i
    return None


def atr(bars: list[Bar], n: int = ATR_BARS) -> float | None:
    """Average true range of the last n bars (trader-exit's atr_of: the first bar uses its own range)."""
    if not bars:
        return None
    trs, prev = [], None
    for b in bars:
        tr = b.h - b.l
        if prev is not None:
            tr = max(tr, abs(b.h - prev), abs(b.l - prev))
        trs.append(tr)
        prev = b.c
    use = trs[-n:]
    return sum(use) / len(use)


def _away(x: float, long: bool) -> float:
    """Round a stop to the paisa away from the entry: down for a long, up for a short."""
    c = round(x * 100, 4)
    return (math.floor(c) if long else math.ceil(c)) / 100.0


def make_plan(entry: float, side: str, rule: str, or_high: float | None, or_low: float | None,
              atr_value: float | None, target_r: float, atr_mult: float = 1.5) -> dict[str, Any]:
    """Stop and target before the entry (trader-exit). Raises PlanError with the reason."""
    long = side == "long"
    if rule in ("or_mid", "or_low"):
        if or_high is None or or_low is None:
            raise PlanError("this stop rule needs the opening range")
        raw = (or_high + or_low) / 2 if rule == "or_mid" else (or_low if long else or_high)
        label = "opening-range midpoint" if rule == "or_mid" else ("opening-range low" if long else "opening-range high")
    elif rule == "atr":
        if not atr_value:
            raise PlanError("an ATR stop needs the session's bars")
        raw = entry - atr_mult * atr_value if long else entry + atr_mult * atr_value
        label = f"{atr_mult:g} x ATR({ATR_BARS})"
    else:
        raise PlanError(f"unknown stop rule {rule!r}")
    stop = _away(raw, long)
    risk = (entry - stop) if long else (stop - entry)
    if risk <= 0:
        raise PlanError(f"the stop {stop:.2f} ({label}) is on the wrong side of the entry {entry:.2f}")
    if risk < entry * MIN_RISK_PCT / 100:
        raise PlanError(f"the stop is {risk:.2f} from the entry, under 0.05 % of the price: too tight to survive "
                        "the spread")
    target = round(entry + target_r * risk, 2) if long else round(entry - target_r * risk, 2)
    return {"side": side, "entry": round(entry, 2), "stop": stop, "stop_rule": rule, "stop_label": label,
            "target": target, "target_r": target_r, "risk_per_share": round(risk, 2)}


# ============================================================================ the intraday Time Machine
def build_pool(sessions: list[tuple[str, list[Bar]]]) -> np.ndarray:
    """pool[slot, session] = (open, high, low, close) / the previous bar's close, for slots 1..74."""
    pool = np.ones((SESSION_BARS, len(sessions), 4))
    for j, (_, bars) in enumerate(sessions):
        for i in range(1, SESSION_BARS):
            pc = bars[i - 1].c
            b = bars[i]
            pool[i, j] = (b.o / pc, b.h / pc, b.l / pc, b.c / pc)
    return pool


def simulate(pool: np.ndarray, entry: float, stop: float, target: float, k: int, last: int, *,
             replays: int = 2000, seed: int = 19, window: int = 2, side: str = "long") -> dict[str, Any]:
    """Replays of bars k+1..last from the entry: each bar drawn from a past session's bar at the same time of day
    (± window), scaled onto the running price; the stop is checked before the target in every bar."""
    bars = np.arange(k + 1, last + 1)
    if len(bars) == 0:
        raise PlanError("no bars left to replay before the flat-by time")
    n = pool.shape[1]
    if n < 20:
        raise PlanError(f"only {n} full past sessions; the Time Machine needs at least 20")
    rng = np.random.default_rng(seed)
    off = rng.integers(-window, window + 1, size=(replays, len(bars))) if window else 0
    slots = np.clip(bars[None, :] + off, 1, SESSION_BARS - 1)
    sess = rng.integers(0, n, size=(replays, len(bars)))
    draws = slots * n + sess
    growth, odds = M.replay_asset(draws, pool.reshape(-1, 4), entry, stop=stop, target=target,
                                  side="buy" if side == "long" else "sell")
    closes = np.sort(entry * growth[:, -1])
    sub = np.sort(entry * growth[:M.BAND_PATHS], axis=0)
    bands = [[round(M.pct(sub[:, j], q), 2) for q in M.BAND_Q] for j in range(sub.shape[1])]
    line, notes = M.stop_target_verdict(odds, f"{slot_close(last)} IST")
    return {**odds, "replays": replays, "seed": seed, "window": window, "bars_left": len(bars),
            "from": slot_close(k), "until": slot_close(last), "pool_sessions": n,
            "median_close": round(M.pct(closes, 0.5), 2), "p5_close": round(M.pct(closes, 0.05), 2),
            "p95_close": round(M.pct(closes, 0.95), 2), "bands": bands,
            "band_times": [slot_close(int(b)) for b in bars], "verdict": line, "notes": notes}


def history_replay(sessions: list[tuple[str, list[Bar]]], or_n: int, stop_rule: str, target_r: float, last: int,
                   side: str = "long") -> dict[str, Any]:
    """The same opening-range rule on every past full session: what really happened, not a simulation."""
    long = side == "long"
    trades = []
    for d, bars in sessions:
        k = orb_trigger(bars, or_n, last, side)
        if k is None:
            continue
        oh, ol = opening_range(bars, or_n)
        e = round(bars[k].c, 2)
        try:
            plan = make_plan(e, side, stop_rule, oh, ol, atr(bars[:k + 1]), target_r)
        except PlanError:
            continue
        s, t = plan["stop"], plan["target"]
        risk = plan["risk_per_share"]
        out = None
        for b in bars[k + 1:last + 1]:
            if (b.l <= s) if long else (b.h >= s):
                out = "stop"
                break
            if (b.h >= t) if long else (b.l <= t):
                out = "target"
                break
        cl = bars[last].c
        R = target_r if out == "target" else -1.0 if out == "stop" else ((cl - e) if long else (e - cl)) / risk
        trades.append({"date": d, "time": slot_close(k), "entry": e, "outcome": out or "flat_by", "R": round(R, 2)})
    n_t = len(trades)
    return {"sessions": len(sessions), "triggered": n_t,
            "target": sum(t["outcome"] == "target" for t in trades), "stop": sum(t["outcome"] == "stop" for t in trades),
            "flat_by": sum(t["outcome"] == "flat_by" for t in trades),
            "avg_R": round(sum(t["R"] for t in trades) / n_t, 3) if n_t else None, "trades": trades[-10:]}


def history_line(h: dict[str, Any]) -> str:
    if not h["triggered"]:
        return f"History: the same rule never fired in the last {h['sessions']} sessions."
    return (f"History: the same rule fired on {h['triggered']} of the last {h['sessions']} sessions: {h['target']} "
            f"target, {h['stop']} stop, {h['flat_by']} still open at the flat-by time; average R {h['avg_R']:+.3f}.")


# ============================================================================ costs, fills and sizing
DEFAULT_CHARGES = {  # Groww's published intraday equity charges (estimates; brokers revise them)
    "brokerage_pct": 0.1, "brokerage_max": 20.0, "brokerage_min": 5.0,  # per executed order
    "stt_sell_pct": 0.025, "stamp_buy_pct": 0.003, "exchange_pct": 0.00297, "sebi_pct": 0.0001, "gst_pct": 18.0,
}


def charges(buy_value: float, sell_value: float, c: dict[str, float] | None = None) -> dict[str, float]:
    """Estimated charges for one intraday round trip (a buy and a sell order) on NSE."""
    c = {**DEFAULT_CHARGES, **(c or {})}

    def brokerage(v: float) -> float:
        return max(c["brokerage_min"], min(c["brokerage_max"], v * c["brokerage_pct"] / 100)) if v > 0 else 0.0

    b = brokerage(buy_value) + brokerage(sell_value)
    exch = (buy_value + sell_value) * c["exchange_pct"] / 100
    sebi = (buy_value + sell_value) * c["sebi_pct"] / 100
    stt = sell_value * c["stt_sell_pct"] / 100
    stamp = buy_value * c["stamp_buy_pct"] / 100
    gst = (b + exch + sebi) * c["gst_pct"] / 100
    total = b + exch + sebi + stt + stamp + gst
    return {"brokerage": round(b, 2), "exchange": round(exch, 2), "sebi": round(sebi, 2), "stt": round(stt, 2),
            "stamp_duty": round(stamp, 2), "gst": round(gst, 2), "total": round(total, 2)}


def fill(price: float, action: str, slippage_bps: float) -> float:
    """A simulated fill: the live price moved against us by the slippage (buys higher, sells lower)."""
    f = slippage_bps / 10_000
    return round(price * (1 + f) if action == "buy" else price * (1 - f), 2)


def size(equity: float, cash: float, entry: float, risk_per_share: float, s: dict[str, Any]) -> dict[str, Any]:
    """Whole shares: the floor of the smallest of max loss / risk, the position cap / entry and the cash / entry."""
    max_loss = equity * s["risk_per_trade_pct"] / 100
    cap = equity * s["max_position_pct"] / 100
    limits = {"max_loss": max_loss / risk_per_share, "position_cap": cap / entry, "cash": cash / entry}
    binding = min(limits, key=limits.get)
    qty = max(0, math.floor(min(limits.values()) + 1e-9))
    return {"quantity": qty, "binding": binding, "max_loss": round(max_loss, 2), "position_cap": round(cap, 2),
            "loss_at_stop": round(qty * risk_per_share, 2), "value": round(qty * entry, 2)}


# ============================================================================ focus score
def focus_score(*, today: list[Bar], pool_days: list[tuple[str, list[Bar]]], or_n: int, price: float | None,
                prev_close: float | None, news: list[dict[str, Any]], allow_short: bool) -> dict[str, Any]:
    """A transparent 0-100 score of how much a stock is 'in play' this morning, with the reasons in numbers. It ranks
    what to watch; it is not a buy signal (the trigger and the Time Machine decide that).
      breakout   up to 30: closed beyond the opening range already (30), or within 1 % of it
      volume     up to 25: today's volume so far against the median of the same slots in past sessions (3x = full)
      move       up to 15: today's move from yesterday's close (3 % = full)
      news       up to 20: fresh headlines (5 each, max 15) + 5 when one is tagged results / order / deal / analyst
      range      10 when the opening range is 0.3-2.5 % of the price (tight enough to risk, wide enough to move)"""
    reasons, score = [], 0.0
    rng = opening_range(today, or_n)
    last = today[-1].c if today else None
    px = price or last
    out: dict[str, Any] = {"or_high": None, "or_low": None, "breakout": None}
    if rng and px:
        oh, ol = rng
        out.update(or_high=round(oh, 2), or_low=round(ol, 2))
        up = orb_trigger(today, or_n, SESSION_BARS - 1, "long")
        down = orb_trigger(today, or_n, SESSION_BARS - 1, "short") if allow_short else None
        if up is not None or down is not None:
            score += 30
            out["breakout"] = "up" if up is not None else "down"
            reasons.append(f"broke {'above' if up is not None else 'below'} the opening range "
                           f"({oh:.2f} / {ol:.2f}) at {slot_close(up if up is not None else down)}")
        else:
            dist = (oh - px) / px
            if 0 <= dist <= 0.01:
                score += 20 * (1 - dist / 0.01)
                reasons.append(f"{100 * dist:.2f} % below the opening-range high {oh:.2f}")
        width = (oh - ol) / px
        if 0.003 <= width <= 0.025:
            score += 10
            reasons.append(f"opening range {100 * width:.2f} % of the price")
    if today and pool_days:
        s = today[-1].slot
        vol_now = sum(b.v for b in today)
        past = [sum(b.v for b in bars[:s + 1]) for _, bars in pool_days[-20:]]
        med = float(np.median(past)) if past else 0.0
        if med > 0:
            rv = vol_now / med
            score += 25 * min(rv, 3.0) / 3.0
            out["relative_volume"] = round(rv, 2)
            reasons.append(f"volume {rv:.1f}x the usual by {slot_close(s)}")
    if px and prev_close:
        ch = px / prev_close - 1
        out["change_pct"] = round(100 * ch, 2)
        score += 15 * min(abs(ch) / 0.03, 1.0)
        if abs(ch) >= 0.005:
            reasons.append(f"{100 * ch:+.2f} % on the day")
    fresh = len(news)
    if fresh:
        score += min(15, 5 * fresh)
        tags = sorted({t for n in news for t in n.get("tags", [])})
        if set(tags) & {"results", "order_win", "deal", "analyst", "block_deal"}:
            score += 5
        reasons.append(f"{fresh} headline(s) in the last day" + (f" ({', '.join(tags)})" if tags else ""))
    out.update(score=round(score, 1), reasons=reasons)
    return out


# ============================================================================ the risk check
def entry_checks(s: dict[str, Any], day: dict[str, Any], *, symbol: str, side: str, quantity: int, value: float,
                 cash: float, equity: float, open_symbols: set[str], open_count: int, holdings: set[str],
                 tm: dict[str, Any] | None, now_hhmm: str) -> list[str]:
    """Why an entry may not go ahead (an empty list means PASS), trader-risk style: every limit, in words."""
    why = []
    if day.get("target_hit"):
        why.append(f"today's {s['target_profit_pct']:g} % target is already reached: done for the day")
    if day.get("loss_limit_hit"):
        why.append(f"today's {s['max_daily_loss_pct']:g} % loss limit was hit: done for the day")
    if not (s["entry_start"] <= now_hhmm < s["entry_end"]):
        why.append(f"outside the entry window {s['entry_start']}-{s['entry_end']} IST")
    if day.get("trades", 0) >= s["max_trades_per_day"]:
        why.append(f"{s['max_trades_per_day']} trades already today")
    if open_count >= s["max_open_positions"]:
        why.append(f"{s['max_open_positions']} positions already open")
    if symbol in open_symbols:
        why.append(f"already holding an intraday position in {symbol}")
    if side == "short" and not s["allow_short"]:
        why.append("short selling is off")
    if side == "short" and s["protect_holdings"] and symbol in holdings:
        why.append(f"{symbol} is a protected holding: the desk never sells it")
    if quantity <= 0:
        why.append("not even one share fits the risk budget, the position cap and the cash")
    if value > cash + 1e-6:
        why.append(f"needs {value:,.2f} but only {cash:,.2f} cash is free")
    if equity > 0 and value > equity * s["max_position_pct"] / 100 + 0.01:
        why.append(f"position {100 * value / equity:.1f} % of equity, over {s['max_position_pct']:g} %")
    if tm:
        lv = M.lean(tm)
        if tm.get("avg_R") is not None and tm["avg_R"] <= s["min_avg_r"]:
            why.append(f"Time Machine average R {tm['avg_R']:+.3f} is not above {s['min_avg_r']:g}")
        if lv is not None and lv[0] <= -M.COIN_FLIP:
            why.append("the Time Machine leans toward the stop")
    return why
