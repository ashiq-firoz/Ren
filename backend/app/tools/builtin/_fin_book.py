"""Fund Manager book and decision ledger: JSON in the org's shared workspace (leading underscore → not a tool module).

    shared/fund/<fund>/book.json        holdings, cash, base currency, benchmark, limits
    shared/fund/<fund>/decisions.json   every rating with its predicted probabilities, settled once its window traded
    shared/fund/<fund>/reports/         review reports and charts

Files rather than tables, so a scheduled review (a fresh task each time) picks up where the last one left off, and
people can read every figure on the Outputs page. Paper only: nothing here places an order.

Adapted (copied and changed, never imported) from TradingAgents (Apache License 2.0, Copyright Tauric Research):
the book model that keeps "no book", "a flat book" and "positions" distinct (tradingagents/portfolio.py); the
decision log that records each call once per instrument and date and settles it later
(tradingagents/memory/log.py); settlement from the first close after the decision date, only once the whole holding
window has traded, against the benchmark's closes on the same days (tradingagents/memory/settlement.py); and scoring
by rating, where Hold claims no direction (tradingagents/backtest.py). Changed: no model "reflection" — a settled
call's lesson is its numbers (alpha, Brier contribution, whether the outcome fell inside the predicted 5-95 % band).
"""
from __future__ import annotations

import json
import os
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, Field, ValidationError

from app.tools.base import ToolContext, ToolError
from app.tools.builtin import _fin_data as D
from app.tools.builtin import _fin_math as M

FUND_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
DIRECTION = {"Buy": 1, "Overweight": 1, "Hold": 0, "Underweight": -1, "Sell": -1}


class Position(BaseModel):
    symbol: str = Field(description="Yahoo symbol, e.g. AAPL or RELIANCE.NS")
    quantity: float = Field(description="Units held; negative only if short selling is allowed")
    average_price: float | None = Field(default=None, description="Average cost per unit, in the instrument's currency")


class Limits(BaseModel):
    cash_buffer_pct: float = Field(default=M.DEFAULT_LIMITS["cash_buffer_pct"], ge=0, le=100)
    max_position_pct: float = Field(default=M.DEFAULT_LIMITS["max_position_pct"], gt=0, le=100)
    min_trade_value: float = Field(default=M.DEFAULT_LIMITS["min_trade_value"], ge=0)
    max_turnover_pct: float = Field(default=M.DEFAULT_LIMITS["max_turnover_pct"], ge=0, le=200)
    max_var_pct: float = Field(default=M.DEFAULT_LIMITS["max_var_pct"], gt=0, le=100)
    max_beta: float = Field(default=M.DEFAULT_LIMITS["max_beta"], gt=0)
    blocked: list[str] = Field(default_factory=list)
    allow_short: bool = False
    fractional: bool = False


class FundBook(BaseModel):
    name: str
    base_currency: Literal["USD", "INR"] = "USD"
    benchmark: str = "SPY"
    cash: float = 0.0
    positions: list[Position] = Field(default_factory=list)
    limits: Limits = Field(default_factory=Limits)
    risk_free_rate: float = Field(default=0.0, description="Annual rate used by Sharpe, Sortino and alpha")
    horizon_days: int = Field(default=21, ge=1, le=252)
    updated_at: str | None = None

    def holdings(self) -> dict[str, float]:
        return {p.symbol: p.quantity for p in self.positions if abs(p.quantity) > 1e-12}


def fund_name(name: str | None) -> str:
    n = (name or "main").strip().lower()
    if not FUND_NAME.match(n):
        raise ToolError(f"fund name {name!r}: use lowercase letters, digits, '-' or '_' (e.g. 'main', 'india-growth')")
    return n


def fund_dir(ctx: ToolContext, fund: str) -> Path:
    d = ctx.workspace.resolve(f"shared/fund/{fund_name(fund)}/book.json", for_write=True).parent
    d.mkdir(parents=True, exist_ok=True)
    return d


def write_json(path: Path, doc: Any) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=1, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        raise ToolError(f"{path.name} in the fund folder is not valid JSON: {e}") from e


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_book(ctx: ToolContext, fund: str) -> FundBook | None:
    """The fund's book, or None when none has been set (which is not the same as a flat book)."""
    doc = read_json(fund_dir(ctx, fund) / "book.json", None)
    if doc is None:
        return None
    try:
        return FundBook.model_validate(doc)
    except ValidationError as e:
        raise ToolError(f"the {fund} fund's book.json does not validate: {e}") from e


def save_book(ctx: ToolContext, book: FundBook) -> Path:
    if not ctx.can_write:
        raise ToolError("Your role is read-only: you can't change the fund's book.")
    book.updated_at = now_iso()
    path = fund_dir(ctx, book.name) / "book.json"
    write_json(path, book.model_dump())
    return path


def normalise_book(book: FundBook) -> FundBook:
    """Resolve every symbol to its Yahoo spelling and market; merge duplicates; check the benchmark."""
    merged: dict[str, Position] = {}
    for p in book.positions:
        sym = D.resolve_symbol(p.symbol).symbol
        if sym in merged:
            q = merged[sym]
            total = q.quantity + p.quantity
            cost = None
            if q.average_price is not None and p.average_price is not None and total:
                cost = (q.quantity * q.average_price + p.quantity * p.average_price) / total
            merged[sym] = Position(symbol=sym, quantity=total, average_price=cost)
        else:
            merged[sym] = Position(symbol=sym, quantity=p.quantity, average_price=p.average_price)
    if not book.limits.allow_short and any(p.quantity < 0 for p in merged.values()):
        raise ToolError("a negative quantity is a short position, but limits.allow_short is off")
    bench = D.resolve_symbol(book.benchmark).symbol
    blocked = [D.resolve_symbol(b).symbol for b in book.limits.blocked]
    return book.model_copy(update={"positions": list(merged.values()), "benchmark": bench,
                                   "limits": book.limits.model_copy(update={"blocked": blocked})})


# ============================================================================ decision ledger
def ledger_path(ctx: ToolContext, fund: str) -> Path:
    return fund_dir(ctx, fund) / "decisions.json"


def load_ledger(ctx: ToolContext, fund: str) -> list[dict[str, Any]]:
    doc = read_json(ledger_path(ctx, fund), {"decisions": []})
    return list(doc.get("decisions") or [])


def save_ledger(ctx: ToolContext, fund: str, entries: list[dict[str, Any]]) -> None:
    if not ctx.can_write:
        raise ToolError("Your role is read-only: you can't record decisions.")
    write_json(ledger_path(ctx, fund), {"fund": fund, "updated_at": now_iso(), "decisions": entries})


def record(ctx: ToolContext, fund: str, new: list[dict[str, Any]]) -> tuple[int, int]:
    """Append decisions; one per (symbol, as_of, horizon), whether pending or settled, so a re-run of the same
    review never counts a call twice. Returns (added, already there)."""
    entries = load_ledger(ctx, fund)
    seen = {(e["symbol"], e["as_of"], e["horizon_days"]) for e in entries}
    added = 0
    for e in new:
        key = (e["symbol"], e["as_of"], e["horizon_days"])
        if key in seen:
            continue
        seen.add(key)
        entries.append({"id": uuid.uuid4().hex[:12], "status": "pending", "recorded_at": now_iso(), **e})
        added += 1
    if added:
        save_ledger(ctx, fund, entries)
    return added, len(new) - added


def settle_entry(entry: dict[str, Any], closes: dict[str, tuple[list[str], np.ndarray]]) -> dict[str, Any] | None:
    """Outcome of one pending call, or None while its window has not fully traded. The position is entered at the
    first close after the decision date and held for `horizon_days` sessions; the benchmark is valued at its last
    close on or before each end. `closes` maps symbol → (dates, adjusted closes in the decision's currency)."""
    h = int(entry["horizon_days"])
    weights = entry.get("weights") or {entry["symbol"]: 1.0}
    rets, entry_day, exit_day = [], None, None
    for sym, w in weights.items():
        if sym not in closes:
            return None
        dates, c = closes[sym]
        i = int(np.searchsorted(np.array(dates), entry["as_of"], side="right"))
        if i + h >= len(dates):
            return None
        rets.append((w, c[i + h] / c[i] - 1.0))
        if entry_day is None or dates[i] > entry_day:
            entry_day = dates[i]
        if exit_day is None or dates[i + h] > exit_day:
            exit_day = dates[i + h]
    ret = sum(w * r for w, r in rets)  # the uninvested remainder is cash, which earns nothing here
    bench = entry.get("benchmark")
    if bench not in closes:
        return None
    bd, bc = closes[bench]
    bd_arr = np.array(bd)
    bi = int(np.searchsorted(bd_arr, entry_day, side="right")) - 1
    bj = int(np.searchsorted(bd_arr, exit_day, side="right")) - 1
    if bi < 0 or bj <= bi or bd[-1] < exit_day:
        return None
    bret = float(bc[bj] / bc[bi] - 1.0)
    beat = ret > bret
    out = {"entry_date": entry_day, "exit_date": exit_day, "return": M.r4(ret), "benchmark_return": M.r4(bret),
           "alpha": M.r4(ret - bret), "beat_benchmark": bool(beat), "settled_at": now_iso()}
    if entry.get("p_beat") is not None:
        out["brier"] = M.r4((entry["p_beat"] - (1.0 if beat else 0.0)) ** 2)
    if entry.get("p5") is not None and entry.get("p95") is not None:
        out["in_band"] = bool(entry["p5"] <= ret <= entry["p95"])
    d = DIRECTION.get(entry.get("rating"), 0)
    out["direction_right"] = None if d == 0 else bool((ret - bret) * d > 0)
    return out


def track_record(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Settled calls scored by rating (hit rate of the direction claimed, mean alpha), plus the calibration of the
    probabilities behind them: Brier score against a coin flip's 0.25 and the share of outcomes inside the 5-95 %
    band. REVIEW calls claim nothing, so they are counted apart."""
    settled = [e for e in entries if e.get("status") == "settled"]
    pending = [e for e in entries if e.get("status") == "pending"]
    by: dict[str, dict[str, Any]] = {}
    for r in dict.fromkeys(e["rating"] for e in settled):
        group = [e for e in settled if e["rating"] == r]
        alphas = [e["outcome"]["alpha"] for e in group]
        dirs = [e["outcome"]["direction_right"] for e in group if e["outcome"].get("direction_right") is not None]
        by[r] = {"count": len(group), "mean_alpha": M.r4(float(np.mean(alphas))),
                 "direction_hit_rate": M.r4(float(np.mean(dirs))) if dirs else None}
    briers = [e["outcome"]["brier"] for e in settled if e["outcome"].get("brier") is not None]
    bands = [e["outcome"]["in_band"] for e in settled if e["outcome"].get("in_band") is not None]
    out = {"settled": len(settled), "pending": len(pending),
           "review_calls": sum(1 for e in entries if e.get("rating") == M.REVIEW), "by_rating": by}
    if briers:
        b = float(np.mean(briers))
        out.update({"brier": M.r4(b), "brier_skill_vs_coin_flip": M.r4(1.0 - b / 0.25)})
    if bands:
        out["band_coverage_90"] = M.r4(float(np.mean(bands)))
    if not settled:
        out["note"] = "no call has finished its holding window yet"
    return out
