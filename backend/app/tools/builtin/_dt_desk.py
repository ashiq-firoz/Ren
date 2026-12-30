"""Day Trader paper desk: wallet, settings, protected holdings, positions, trades, each day's state, activity and the
desk chat, as JSON in the org's shared workspace (leading underscore → not a tool module).

    shared/daytrader/<desk>/desk.json            settings, running flag, cash, holdings, open positions, today
    shared/daytrader/<desk>/trades.json          every simulated trade, open and closed
    shared/daytrader/<desk>/results.json         one row per finished trading day
    shared/daytrader/<desk>/chat.json            the desk's own chat with the Day Trader agent
    shared/daytrader/<desk>/days/<date>/         focus.json, activity.json and the day's charts
    shared/daytrader/<desk>/reports/             daily reports

Simulation only: money here is a number in a file, and nothing reaches a broker.
"""
from __future__ import annotations

import json
import os
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

from app.tools.base import ToolError
from app.tools.builtin import _fin_data as D

DESK_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
DISCLAIMER = ("Simulation with live NSE prices from Yahoo Finance (free, unofficial, can lag): no order reaches a "
              "broker. Fills are the live price with slippage and estimated Groww intraday charges. Replays of past "
              "sessions are simulations, not predictions; most day traders lose money. Not investment advice.")


class DtSettings(BaseModel):
    target_profit_pct: float = Field(10.0, gt=0, le=100)
    max_daily_loss_pct: float = Field(2.0, gt=0, le=50)
    risk_per_trade_pct: float = Field(0.5, gt=0, le=10)
    max_position_pct: float = Field(25.0, gt=0, le=100)
    max_trades_per_day: int = Field(6, ge=1, le=50)
    max_open_positions: int = Field(3, ge=1, le=20)
    target_r: float = Field(2.0, gt=0, le=10)
    stop_rule: Literal["or_mid", "or_low", "atr"] = "or_mid"
    or_minutes: int = Field(15, ge=5, le=60)
    entry_start: str = "09:30"
    entry_end: str = "14:45"
    flat_by: str = "15:15"
    report_at: str = "17:30"
    protect_holdings: bool = True
    allow_short: bool = False
    universe: Literal["NIFTY50", "WATCHLIST"] = "NIFTY50"
    watchlist: list[str] = Field(default_factory=list)
    slippage_bps: float = Field(5.0, ge=0, le=100)
    focus_size: int = Field(10, ge=1, le=30)
    min_avg_r: float = Field(0.0, ge=-1, le=5)
    replays: int = Field(2000, ge=200, le=20000)
    seed: int = Field(19, ge=0)

    @field_validator("entry_start", "entry_end", "flat_by", "report_at")
    @classmethod
    def _hhmm(cls, v: str) -> str:
        if not HHMM.match(v or ""):
            raise ValueError("use HH:MM, 24-hour IST")
        return v

    @field_validator("or_minutes")
    @classmethod
    def _five(cls, v: int) -> int:
        if v % 5:
            raise ValueError("the opening range is a whole number of 5-minute bars")
        return v

    @field_validator("watchlist")
    @classmethod
    def _tickers(cls, v: list[str]) -> list[str]:
        out = []
        for s in v:
            inst = D.resolve_symbol(s)
            if inst.market.code not in ("NSE", "BSE") or inst.symbol.startswith("^"):
                raise ValueError(f"{s}: the desk trades NSE/BSE stocks and ETFs only")
            out.append(inst.symbol)
        return list(dict.fromkeys(out))


def check_settings(s: DtSettings) -> None:
    if not ("09:15" <= s.entry_start < s.entry_end <= s.flat_by <= "15:30"):
        raise ToolError("times must run 09:15 ≤ entry_start < entry_end ≤ flat_by ≤ 15:30 IST")
    if s.report_at < "15:30":
        raise ToolError("report_at must be after the 15:30 close")


def now_iso() -> str:
    return D.utc_now().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")  # the market clock (pinned in tests)


def desk_name(name: str | None) -> str:
    n = (name or "main").strip().lower()
    if not DESK_NAME.match(n):
        raise ToolError(f"desk name {name!r}: lowercase letters, digits, '-' or '_'")
    return n


def desk_root(org_id: str, desk: str) -> Path:
    from app.core.config import settings

    p = Path(settings.workspaces_dir) / org_id / "shared" / "daytrader" / desk_name(desk)
    p.mkdir(parents=True, exist_ok=True)
    return p


def vpath(org_id: str, desk: str, *parts: str) -> str:
    """The workspace path the files API serves (shared/...)."""
    return "/".join(["shared", "daytrader", desk_name(desk), *parts])


def write_json(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except ValueError as e:
        raise ToolError(f"{path.name} in the desk folder is not valid JSON: {e}") from e


def lock(org_id: str, desk: str):
    return D._lock(f"desk:{org_id}:{desk_name(desk)}")


def new_day(date: str) -> dict[str, Any]:
    return {"date": date, "trading_day": None, "start_equity": None, "realized_pnl": 0.0, "charges": 0.0,
            "trades": 0, "wins": 0, "losses": 0, "target_hit": False, "loss_limit_hit": False, "scan_done": False,
            "scan_at": None, "squared_off": False, "report_done": False, "equity_curve": []}


def blank(desk: str) -> dict[str, Any]:
    return {"desk": desk_name(desk), "version": 1, "settings": DtSettings().model_dump(), "running": False,
            "started_at": None, "stopped_at": None, "cash": 0.0, "start_capital": 0.0, "funded_at": None,
            "holdings": [], "positions": [], "day": new_day(""), "updated_at": None}


def load(org_id: str, desk: str) -> dict[str, Any]:
    st = read_json(desk_root(org_id, desk) / "desk.json", None) or blank(desk)
    st["settings"] = DtSettings.model_validate({**DtSettings().model_dump(), **(st.get("settings") or {})}).model_dump()
    return st


def save(org_id: str, desk: str, st: dict[str, Any]) -> None:
    st["updated_at"] = now_iso()
    write_json(desk_root(org_id, desk) / "desk.json", st)


def update_settings(st: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    unknown = set(changes) - set(DtSettings.model_fields)
    if unknown:
        raise ToolError(f"unknown setting(s) {sorted(unknown)}; known: {sorted(DtSettings.model_fields)}")
    try:
        s = DtSettings.model_validate({**st["settings"], **changes})
    except ValidationError as e:
        raise ToolError(f"settings do not validate: {e}") from e
    check_settings(s)
    st["settings"] = s.model_dump()
    return st


def fund(st: dict[str, Any], amount: float) -> dict[str, Any]:
    if st["positions"]:
        raise ToolError("positions are open: stop the desk (which squares them off) before resetting the wallet")
    if not (1000 <= amount <= 1e9):
        raise ToolError("the simulation amount must be between ₹1,000 and ₹100 crore")
    st.update(cash=round(float(amount), 2), start_capital=round(float(amount), 2), funded_at=now_iso())
    st["day"] = new_day(st["day"].get("date") or "")
    return st


def set_holdings(st: dict[str, Any], holdings: list[dict[str, Any]]) -> dict[str, Any]:
    out = []
    for h in holdings:
        inst = D.resolve_symbol(str(h.get("symbol") or ""))
        q = float(h.get("quantity") or 0)
        if q <= 0:
            continue
        avg = h.get("average_price")
        out.append({"symbol": inst.symbol, "quantity": q, "average_price": float(avg) if avg else None})
    st["holdings"] = out
    return st


# ============================================================================ trades, activity, results, chat
def trades(org_id: str, desk: str) -> list[dict[str, Any]]:
    return read_json(desk_root(org_id, desk) / "trades.json", {"trades": []}).get("trades") or []


def save_trades(org_id: str, desk: str, rows: list[dict[str, Any]]) -> None:
    write_json(desk_root(org_id, desk) / "trades.json", {"trades": rows})


def new_trade_id() -> str:
    return uuid.uuid4().hex[:10]


def day_dir(org_id: str, desk: str, date: str) -> Path:
    p = desk_root(org_id, desk) / "days" / date
    p.mkdir(parents=True, exist_ok=True)
    return p


def activity(org_id: str, desk: str, date: str) -> list[dict[str, Any]]:
    return read_json(day_dir(org_id, desk, date) / "activity.json", {"events": []}).get("events") or []


def log(org_id: str, desk: str, date: str, kind: str, text: str, symbol: str | None = None) -> None:
    rows = activity(org_id, desk, date)
    rows.append({"time": now_iso(), "kind": kind, "text": text, "symbol": symbol})
    write_json(day_dir(org_id, desk, date) / "activity.json", {"events": rows[-500:]})


def focus(org_id: str, desk: str, date: str) -> dict[str, Any]:
    return read_json(day_dir(org_id, desk, date) / "focus.json", {"focus": []})


def save_focus(org_id: str, desk: str, date: str, doc: dict[str, Any]) -> None:
    write_json(day_dir(org_id, desk, date) / "focus.json", doc)


def results(org_id: str, desk: str) -> list[dict[str, Any]]:
    return read_json(desk_root(org_id, desk) / "results.json", {"days": []}).get("days") or []


def save_result(org_id: str, desk: str, row: dict[str, Any]) -> None:
    rows = [r for r in results(org_id, desk) if r.get("date") != row["date"]] + [row]
    rows.sort(key=lambda r: r["date"])
    write_json(desk_root(org_id, desk) / "results.json", {"days": rows})


def chat(org_id: str, desk: str) -> list[dict[str, Any]]:
    return read_json(desk_root(org_id, desk) / "chat.json", {"messages": []}).get("messages") or []


def save_chat(org_id: str, desk: str, rows: list[dict[str, Any]]) -> None:
    write_json(desk_root(org_id, desk) / "chat.json", {"messages": rows[-400:]})


def running_desks() -> list[tuple[str, str]]:
    """(org_id, desk) for every desk whose engine is switched on."""
    from app.core.config import settings

    out = []
    for p in Path(settings.workspaces_dir).glob("*/shared/daytrader/*/desk.json"):
        try:
            if json.loads(p.read_text(encoding="utf-8")).get("running"):
                out.append((p.parents[3].name, p.parent.name))
        except (OSError, ValueError):
            continue
    return out
