"""Finance group: the Fund Manager's facts-and-math toolkit for US and Indian (NSE / BSE) stocks, ETFs and indices.

Every figure comes from data (Yahoo Finance daily bars, SEC EDGAR or Yahoo statements) or from deterministic math in
`_fin_math` (risk statistics, a regime Markov chain, the Time Machine's Monte Carlo replays, walk-forward scoring,
long-only optimisers, a rules-based risk committee). No model writes a number or a rating. Every tool takes an
`as_of` date and uses nothing after it, so the same code backtests honestly. Paper only: no tool places an order.

Data and math are adapted from day-trader-skill (MIT) and TradingAgents (Apache-2.0); see the headers of
`_fin_math`, `_fin_data` and `_fin_book` for what came from where.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, Field, ValidationError

from app.tools.base import Risk, ToolContext, ToolError, ToolGroup, ToolResult
from app.tools.builtin import _fin_book as B
from app.tools.builtin import _fin_data as D
from app.tools.builtin import _fin_math as M
from app.tools.builtin import _http as H
from app.tools.builtin import _office as O
from app.tools.connectors import ConnectorField, ConnectorKindSpec, register_connector_kind

finance = ToolGroup(
    "finance", "Fund Management",
    "Facts and math for running a paper fund of US and Indian (NSE/BSE) stocks and ETFs: verified prices and "
    "indicators, statements as filed, risk statistics, a regime Markov chain, the Time Machine (10,000 Monte Carlo "
    "replays of real past days plus a walk-forward record), long-only optimisers, a fund book, rebalancing checked by "
    "a rules-based risk committee, and a settled decision ledger. Never places orders.",
    prefix="finance", icon="trending-up", category="data", connector_kinds=("sec_edgar",), connector_optional=True,
)

METHODS = Literal["risk_parity", "min_variance", "inverse_vol", "equal"]
NOT_ADVICE = ("Simulations built from each instrument's own past days, not predictions: earnings, news, policy and "
              "halts can do what those days never did. Not investment advice; nothing here places an order.")


async def _test_sec(config: dict) -> tuple[bool, str]:
    ua = str(config.get("user_agent") or "").strip()
    if not re.search(r"\S+@\S+\.\S+", ua):
        return False, "SEC asks for a name and a contact email, e.g. 'Jane Doe jane@example.com'."
    try:
        await H.api("GET", D.SEC_TICKERS_URL, service="SEC EDGAR", headers={"User-Agent": ua}, raw=True, retries=1,
                    timeout=30)
    except ToolError as e:
        return False, str(e)
    return True, "SEC EDGAR accepted the User-Agent."


register_connector_kind(ConnectorKindSpec(
    kind="sec_edgar", name="SEC EDGAR", icon="landmark", category="data", tool_groups=["finance"],
    description="US company statements as filed (XBRL company facts) and earnings 8-K dates for the Fund Manager.",
    fields=[ConnectorField("user_agent", "User-Agent (your name and email)", required=True,
                           placeholder="Jane Doe jane@example.com",
                           help="SEC requires every request to identify a person or company and an email.")],
    docs_url="https://www.sec.gov/os/accessing-edgar-data", test=_test_sec,
))


# ============================================================================ validation helpers
def _check(cond: bool, msg: str) -> None:
    if not cond:
        raise ToolError(msg)


def _train_days(years: float) -> int:
    _check(1.0 <= years <= 9.0, "years must be between 1 and 9 (the chain is fitted on that much history)")
    return round(years * M.TRADING_DAYS)


def _sim_args(horizon_days: int, replays: int, seed: int) -> None:
    _check(1 <= horizon_days <= 252, "horizon_days must be between 1 and 252 trading days")
    _check(100 <= replays <= 100_000, "replays must be between 100 and 100,000")
    _check(0 <= seed <= 2**32 - 1, "seed must be a non-negative integer")


def _symbols(symbols: list[str], limit: int = 25) -> list[D.Instrument]:
    _check(bool(symbols), "give at least one ticker")
    out = list(dict.fromkeys(D.resolve_symbol(s) for s in symbols))
    _check(len(out) <= limit, f"at most {limit} tickers per call")
    return out


def _pct(x: float | None, d: int = 2) -> str:
    return "n/a" if x is None else f"{100 * x:+.{d}f} %"


def _pp(x: float | None, d: int = 1) -> str:
    return "n/a" if x is None else f"{100 * x:.{d}f} %"


def _money(x: float | None, ccy: str = "") -> str:
    return "n/a" if x is None else f"{x:,.2f}{' ' + ccy if ccy else ''}"


def _compact(summary: dict[str, Any]) -> dict[str, Any]:
    """A path summary without the per-day bands and sample paths (those feed the chart)."""
    return {k: v for k, v in summary.items() if k not in ("bands", "sample_paths")}


def _dated(p: D.Prices, i: int | None) -> str | None:
    return p.dates[i] if i is not None and 0 <= i < len(p.dates) else None


# ============================================================================ universe: prices in one currency on one calendar
@dataclass
class Universe:
    as_of: str
    base: str
    benchmark: str
    local: dict[str, D.Prices]  # as quoted, own calendar
    prices: dict[str, D.Prices]  # base currency, common calendar (benchmark included)
    fx_last: dict[str, float] = field(default_factory=dict)  # instrument currency → base, latest rate

    @property
    def dates(self) -> list[str]:
        return self.prices[self.benchmark].dates

    def price_base(self, sym: str) -> float:
        p = self.local[sym]
        return float(p.raw_close[-1]) * self.fx_last.get(p.currency, 1.0)


async def load_universe(symbols: list[str], benchmark: str, base: str, as_of: str, min_days: int) -> Universe:
    """Load symbols and the benchmark, convert everything into the base currency and keep the days all traded."""
    insts = list(dict.fromkeys([D.resolve_symbol(s) for s in symbols] + [D.resolve_symbol(benchmark)]))
    bench = D.resolve_symbol(benchmark).symbol
    local = await D.load_many(insts, as_of)
    fx: dict[str, D.Prices | None] = {}
    for ccy in {p.currency for p in local.values()}:
        fx[ccy] = await D.load_fx(ccy, base, as_of)
    conv = {s: D.convert(p, fx[p.currency], base) for s, p in local.items()}
    _, aligned = D.align(conv)
    n = len(aligned[bench])
    if n < min_days:
        short = min(local.values(), key=len)
        raise ToolError(f"only {n} common trading days up to {as_of} (shortest history: {short.symbol}, {len(short)} "
                        f"days); this needs {min_days}. Use fewer years or drop the newest listing.")
    fx_last = {c: float(f.close[-1]) for c, f in fx.items() if f is not None}
    return Universe(as_of=as_of, base=base, benchmark=bench, local=local, prices=aligned, fx_last=fx_last)


def _need_days(train_days: int, horizon: int = 0) -> int:
    return train_days + 21 + horizon


# ============================================================================ runs (pure, run in a thread)
def asset_run(a: D.Prices, b: D.Prices, *, horizon: int, replays: int, seed: int, train_days: int,
              windows: int, wf_replays: int, stop: float | None = None, target: float | None = None,
              side: str = "buy", vol_window: int = 20) -> dict[str, Any]:
    """One instrument against its benchmark on a common calendar: chain fit on its own returns, Time Machine
    replays, walk-forward record and the rating."""
    ret, bret = a.returns(), b.returns()
    n = min(train_days, len(ret))
    if n < M.MIN_HISTORY + vol_window:
        raise ToolError(f"{a.symbol}: {n} usable days; the chain needs {M.MIN_HISTORY + vol_window}")
    fit = M.fit_chain(ret[-n:], vol_window)
    draws = M.simulate_draws(fit["states"], fit["P"], fit["current"], horizon, replays, seed)
    entry = float(a.raw_close[-1])
    growth, odds = M.replay_asset(draws, a.ohlc_ratios()[-n:], entry, stop=stop, target=target, side=side)
    bgrowth = M.replay_series(draws, (b.close[1:] / b.close[:-1])[-n:])
    summary = M.path_summary(growth, bgrowth)
    wf = (M.walk_forward(ret, bret, horizon, windows=windows, train_days=n, replays=wf_replays, seed=seed,
                         vol_window=vol_window, labels=a.dates[1:]) if windows else None)
    rating, why = M.rating(summary["p_beat_benchmark"], summary["expected_excess_return"], wf)
    label = f"{horizon} trading days"
    out = {
        "entry_price": M.r4(entry), "last_date": a.dates[-1], "pool_days": int((fit["states"] >= 0).sum()),
        "pool_from": a.dates[-n], "current_state": M.STATE_NAMES[fit["current"]] if fit["current"] >= 0 else None,
        "chain_tests": fit["tests"], "summary": summary,
        "price_median": M.r4(entry * (1 + summary["median_return"])),
        "price_p5": M.r4(entry * (1 + summary["p5_return"])), "price_p95": M.r4(entry * (1 + summary["p95_return"])),
        "verdict": M.direction_verdict(summary["p_beat_benchmark"], b.symbol, label),
        "walk_forward": wf, "rating": rating, "rating_reason": why,
        "bench_median_path": [M.r4(M.pct(np.sort(bgrowth[:M.BAND_PATHS, j]), 0.5)) for j in range(horizon)],
    }
    if odds:
        line, notes = M.stop_target_verdict(odds, label)
        out["stop_target"] = {**odds, "verdict": line, "notes": notes}
    return out


def fund_run(U: Universe, weights: dict[str, float], *, horizon: int, replays: int, seed: int, train_days: int,
             windows: int, wf_replays: int, rf: float = 0.0, vol_window: int = 20) -> dict[str, Any]:
    """A book (weights of NAV, the rest cash) on the common calendar. The benchmark's regime keys the pool and every
    holding takes its own return from the same drawn day, so holdings move together as they really did."""
    syms = [s for s, w in weights.items() if w > 0]
    w = np.array([weights[s] for s in syms])
    cash_w = max(0.0, 1.0 - float(w.sum()))
    b = U.prices[U.benchmark]
    C_full = np.column_stack([U.prices[s].close[1:] / U.prices[s].close[:-1] for s in syms])
    br_full = b.close[1:] / b.close[:-1]
    n = min(train_days, len(br_full))
    if n < M.MIN_HISTORY + vol_window:
        raise ToolError(f"{n} common trading days; the chain needs {M.MIN_HISTORY + vol_window}")
    fit = M.fit_chain(br_full[-n:] - 1.0, vol_window)
    draws = M.simulate_draws(fit["states"], fit["P"], fit["current"], horizon, replays, seed)
    values = M.replay_portfolio(draws, C_full[-n:], w, cash_w)
    bgrowth = M.replay_series(draws, br_full[-n:])
    summary = M.path_summary(values, bgrowth)
    fr = (C_full - 1.0) @ w  # constant weights, rebalanced daily: the history behind the walk-forward and the stats
    wf = (M.walk_forward(fr, br_full - 1.0, horizon, windows=windows, train_days=n, replays=wf_replays, seed=seed,
                         vol_window=vol_window, labels=b.dates[1:], state_ret=br_full - 1.0) if windows else None)
    hist_closes = np.concatenate([[1.0], np.cumprod(1.0 + fr[-n:])])
    stats = M.risk_stats(hist_closes, b.close[-n - 1:], rf)
    rating, why = M.rating(summary["p_beat_benchmark"], summary["expected_excess_return"], wf)
    return {
        "weights": {s: M.r4(x) for s, x in zip(syms, w)}, "cash_weight": M.r4(cash_w),
        "pool_days": int((fit["states"] >= 0).sum()), "pool_from": b.dates[-n], "last_date": b.dates[-1],
        "benchmark_state": M.STATE_NAMES[fit["current"]] if fit["current"] >= 0 else None,
        "chain": M.chain_report(fit), "summary": summary,
        "verdict": M.direction_verdict(summary["p_beat_benchmark"], U.benchmark, f"{horizon} trading days"),
        "walk_forward": wf, "history": stats, "rating": rating, "rating_reason": why,
        "bench_median_path": [M.r4(M.pct(np.sort(bgrowth[:M.BAND_PATHS, j]), 0.5)) for j in range(horizon)],
    }


def _wf_compact(wf: dict[str, Any] | None, rows: int = 6) -> dict[str, Any] | None:
    if not wf:
        return wf
    return {**{k: v for k, v in wf.items() if k != "rows"}, "latest_windows": wf.get("rows", [])[-rows:] if rows else []}


KEY_METRICS = ("p_up", "p_down", "p_beat_benchmark", "expected_return", "median_return", "p5_return", "p95_return", "var95",
               "expected_excess_return", "median_max_drawdown")


def _key(summary: dict[str, Any]) -> dict[str, Any]:
    return {k: summary.get(k) for k in KEY_METRICS}


# ============================================================================ charts
def fan_chart(path: Path, bands: list[list[float]], title: str, subtitle: str, *, bench_median: list[float] | None = None,
              bench_label: str = "Benchmark", levels: list[tuple[str, float]] | None = None) -> None:
    """Fan chart of simulated returns by day: 90 % and middle-half bands, the median, the benchmark's median."""
    from matplotlib.ticker import FuncFormatter, MaxNLocator

    from app.tools.builtin import analytics as A

    fig, ax = A._fig()
    q = (np.array([[1.0] * 5] + bands, dtype=float) - 1.0) * 100
    x = np.arange(len(q))
    ax.fill_between(x, q[:, 0], q[:, 4], color=A.ACCENT, alpha=0.13, linewidth=0, label="90 % of replays")
    ax.fill_between(x, q[:, 1], q[:, 3], color=A.ACCENT, alpha=0.3, linewidth=0, label="Middle half")
    ax.plot(x, q[:, 2], color=A.INK, linewidth=2.2, label="Median")
    if bench_median:
        bm = (np.array([1.0] + bench_median) - 1.0) * 100
        ax.plot(x, bm, color=A.BRONZE, linewidth=1.8, linestyle="--", label=f"{bench_label} median")
    for label, val in levels or []:
        ax.axhline(val * 100, color=A.BRONZE, linewidth=1, linestyle=":")
        ax.text(len(q) - 1, val * 100, f" {label}", color=A.SOFT, fontsize=8.5, va="bottom", ha="right")
    ax.axhline(0, color=A.MUTED, linewidth=0.8)
    ax.set_xlim(0, len(q) - 1)
    ax.xaxis.set_major_locator(MaxNLocator(integer=True))
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:+.0f}%"))
    leg = ax.legend(frameon=False, fontsize=9, loc="upper left", ncol=4, bbox_to_anchor=(0, 1.08))
    for t in leg.get_texts():
        t.set_color(A.SOFT)
    A._titles(fig, ax, title, subtitle, "Trading days ahead", "Return", legend=True)
    A._save_png(fig, path)


def _chart_target(ctx: ToolContext, fund: str | None, name: str) -> Path:
    if fund:
        return O.ws_output(ctx, f"shared/fund/{B.fund_name(fund)}/reports/{name}", default_name=name, ext=".png")
    return O.ws_output(ctx, None, default_name=name, ext=".png", folder="output/fund")


def _chart_risk(args: dict) -> Risk:
    return Risk.MEDIUM if args.get("chart") else Risk.LOW


# ============================================================================ tools: facts
@finance.tool(risk=Risk.LOW, scope="read", timeout=120)
async def prices(ctx: ToolContext, symbols: list[str], as_of: str | None = None, recent_days: int = 5) -> dict:
    """Verified price snapshot per ticker from daily bars up to as_of: what it is (equity, ETF with its underlying,
    index, FX, future), last close as quoted, returns over 1 day to 1 year and year to date, the 52-week range, and
    indicators (SMA 50/200, EMA 10, RSI 14, MACD, Bollinger, ATR). Quote these numbers instead of describing a chart.
    A ticker that fails is reported under errors without failing the others. Find tickers with finance_search.

    Args:
        symbols: Up to 25 tickers. US: AAPL, BRK.B, SPY. India: RELIANCE.NS or NSE:RELIANCE, GOLDIETF.NS (ICICI Prudential Gold ETF), RELIANCE.BO (BSE). Indices: ^NSEI (NIFTY 50), ^BSESN (SENSEX). Reference series: INR=X (USD/INR), GC=F (gold), SI=F (silver), CL=F (crude).
        as_of: Analysis date YYYY-MM-DD (default today). Nothing after it is used.
        recent_days: How many of the latest closes to list (0-30).
    """
    _check(0 <= recent_days <= 30, "recent_days must be between 0 and 30")
    as_of = D.as_of_date(as_of)
    _check(bool(symbols), "give at least one ticker")
    _check(len(symbols) <= 25, "at most 25 tickers per call")
    loaded: dict[str, D.Prices] = {}
    errors = []

    async def one(raw: str):
        try:
            p = await D.load_prices(raw, as_of)
            loaded[p.symbol] = p
        except ToolError as e:
            errors.append({"symbol": raw, "error": str(e)})

    await H.gather_limited([one(s) for s in dict.fromkeys(symbols)], limit=4)
    profiles = dict(zip(loaded, await asyncio.gather(*(D.instrument_profile(s, p) for s, p in loaded.items()))))
    out = []

    def back(c: np.ndarray, k: int) -> float | None:
        return M.r4(c[-1] / c[-1 - k] - 1.0) if len(c) > k else None

    for sym, p in loaded.items():
        c = p.close
        prof = {k: v for k, v in profiles[sym].items() if k not in ("symbol", "source")}
        prev_year = str(int(p.dates[-1][:4]) - 1)
        ye = [i for i, d in enumerate(p.dates) if d[:4] == prev_year]
        yr = p.last(min(252, len(p)))
        out.append({
            "symbol": sym, "name": prof.pop("name", None) or p.name, **prof, "market": p.market.code,
            "currency": p.currency, "last_date": p.dates[-1], "last_close": M.r4(float(p.raw_close[-1])),
            "previous_close": M.r4(float(p.raw_close[-2])) if len(p) > 1 else None,
            "change_1d": M.r4(float(p.raw_close[-1] - p.raw_close[-2])) if len(p) > 1 else None,
            "returns": {**{f"{k}d": back(c, k) for k in (1, 5, 21, 63, 126, 252)},
                        "ytd": M.r4(c[-1] / c[ye[-1]] - 1.0) if ye else None},
            "range_52w_adjusted": {"high": M.r4(float(yr.high.max())), "low": M.r4(float(yr.low.min()))},
            "avg_volume_21d": int(np.mean(p.volume[-21:])) if len(p) >= 21 else None,
            "indicators_adjusted": M.indicators(p.open, p.high, p.low, p.close),
            "recent_closes": [{"date": d, "close": M.r4(float(x))}
                              for d, x in zip(p.dates[-recent_days:], p.raw_close[-recent_days:])] if recent_days else [],
            "source": p.source, "bars": len(p),
        })
    res: dict[str, Any] = {"as_of": as_of, "instruments": out,
                           "note": "Daily bars from Yahoo Finance (free, unofficial, can lag); returns and indicators "
                                   "use split- and dividend-adjusted prices; only finished sessions count."}
    if errors:
        res["errors"] = errors
    if not out:
        raise ToolError("; ".join(f"{e['symbol']}: {e['error']}" for e in errors))
    return res


@finance.tool(risk=Risk.LOW, scope="read", timeout=60)
async def search(ctx: ToolContext, query: str, limit: int = 10,
                 kind: Literal["ETF", "EQUITY", "INDEX", "CURRENCY", "FUTURE"] | None = None) -> dict:
    """Find tickers by name before using any other tool: an Indian ETF, fund house or company ('icici gold etf',
    'nippon nifty bees', 'tata motors'), a US listing ('apple'), an FX pair or a future ('gold futures'). Indian
    listings come from NSE's own lists of every ETF and equity (with each ETF's issuer, underlying and listing
    date); US listings, FX and futures from Yahoo's search. Typos are tolerated. When the top result is not
    confident, or several fit (e.g. many ICICI ETFs), show the candidates and ask the user which one they mean.

    Args:
        query: A name, issuer or underlying, e.g. 'icici gold etf', 'hdfc bank', 'nifty 50 etf', 'apple'.
        limit: How many matches to return (1-25).
        kind: Only this kind of instrument: ETF, EQUITY, INDEX, CURRENCY or FUTURE. Inferred from words like 'etf' or 'shares' when left out.
    """
    _check(1 <= limit <= 25, "limit must be between 1 and 25")
    _check(bool(str(query or "").strip()), "give a name to search for")
    return await D.search_instruments(query, limit, kind)


@finance.tool(risk=Risk.LOW, scope="read", timeout=120)
async def fundamentals(ctx: ToolContext, symbol: str, as_of: str | None = None, quarters: int = 6) -> dict:
    """Quarterly statements known on as_of: revenue, gross / operating / net income, diluted EPS, margins,
    year-on-year growth and trailing-twelve-month totals. US filers come from SEC EDGAR as filed (needs
    SEC_USER_AGENT or the SEC EDGAR connector, else Yahoo); Indian listings come from Yahoo, with SEBI's filing
    deadlines deciding what a historical run may see.

    Args:
        symbol: One ticker, e.g. MSFT or INFY.NS.
        as_of: Analysis date YYYY-MM-DD (default today). Figures filed after it are excluded.
        quarters: Quarters to list, newest first (1-12).
    """
    _check(1 <= quarters <= 12, "quarters must be between 1 and 12")
    as_of = D.as_of_date(as_of)
    return {"as_of": as_of, **await D.fundamentals(ctx, symbol, as_of, quarters)}


@finance.tool(risk=Risk.LOW, scope="read", timeout=180)
async def risk(ctx: ToolContext, symbols: list[str], as_of: str | None = None, years: float = 3.0,
               benchmark: str | None = None, risk_free_rate: float = 0.0) -> dict:
    """Historical risk and return per ticker against a benchmark: CAGR, volatility, Sharpe, Sortino, max drawdown
    with its dates, 1-day 95 % VaR / CVaR, beta, correlation, Jensen's alpha, tracking error and information ratio,
    plus the correlation matrix between the tickers.

    Args:
        symbols: Up to 25 tickers (US or Indian).
        as_of: Analysis date YYYY-MM-DD (default today).
        years: Look-back in years (1-9).
        benchmark: Benchmark ticker. Default: each ticker's own market (SPY for US, ^NSEI for NSE, ^BSESN for BSE).
        risk_free_rate: Annual risk-free rate as a decimal (0.05 = 5 %) for Sharpe, Sortino and alpha.
    """
    days = _train_days(years)
    as_of = D.as_of_date(as_of)
    insts = _symbols(symbols)
    rows = []
    for inst in insts:
        own = await D.load_prices(inst, as_of)  # the quote's own currency and market, not the suffix's guess
        U = await load_universe([inst.symbol], benchmark or own.market.benchmark, own.currency, as_of, 30)
        a, b = U.prices[inst.symbol].last(days + 1), U.prices[U.benchmark].last(days + 1)
        st = M.risk_stats(a.close, b.close, risk_free_rate)
        st["drawdown_peak"] = _dated(a, st.pop("drawdown_peak_index"))
        st["drawdown_trough"] = _dated(a, st.pop("drawdown_trough_index"))
        st["drawdown_recovered"] = _dated(a, st.pop("drawdown_recovery_index"))
        rows.append({"symbol": inst.symbol, "benchmark": U.benchmark, "currency": own.currency,
                     "from": a.dates[0], "to": a.dates[-1], **st})
    out: dict[str, Any] = {"as_of": as_of, "instruments": rows}
    if len(insts) > 1:
        loaded = await D.load_many(insts, as_of)
        _, al = D.align(loaded)
        R = np.column_stack([al[i.symbol].returns()[-days:] for i in insts])
        corr = M.correlation_matrix(R)
        out["correlation"] = {i.symbol: {j.symbol: M.r4(float(corr[x, y])) for y, j in enumerate(insts)}
                              for x, i in enumerate(insts)}
        out["correlation_note"] = "daily returns in each instrument's own currency, on the days all of them traded"
    return out


@finance.tool(risk=Risk.LOW, scope="read", timeout=120)
async def markov(ctx: ToolContext, symbol: str, as_of: str | None = None, years: float = 3.0,
                 vol_window: int = 20) -> dict:
    """Fit the regime Markov chain to a ticker's daily returns and test it. Six states: volatility level (calm /
    normal / stressed, terciles of trailing realised volatility) x direction (up / down day). Returns the transition
    matrix, long-run state shares, expected run lengths (per state and per volatility level), today's state,
    tomorrow's distribution, and two memory tests: does a calm or stressed spell persist (permutation test at a lag
    of vol_window days), and does today's direction predict tomorrow's (chi-square).

    Args:
        symbol: One ticker or index, e.g. ^NSEI or AAPL.
        as_of: Analysis date YYYY-MM-DD (default today).
        years: Years of daily returns to fit on (1-9).
        vol_window: Trading days in the trailing volatility window (5-63).
    """
    _check(5 <= vol_window <= 63, "vol_window must be between 5 and 63")
    days = _train_days(years)
    as_of = D.as_of_date(as_of)
    p = await D.load_prices(symbol, as_of)
    r = p.returns()[-days:]
    try:
        fit = await asyncio.to_thread(M.fit_chain, r, vol_window)
    except M.FinMathError as e:
        raise ToolError(f"{p.symbol}: {e}") from e
    rep = M.chain_report(fit)
    tests = rep["tests"]
    vm, dr = tests["volatility_memory"], tests["direction"]
    reading = [
        (f"Volatility spells: the level {vm['lag_days']} days later depends on today's (G2 {vm['g2']}, "
         f"{vm['method']}, p = {vm['p_value']}) → "
         f"{'calm and stressed spells persist' if vm['significant'] else 'no significant persistence'} at 5 %."),
        (f"Direction: G2 {dr['g2']} on {dr['df']} df, p = {dr['p_value']} → "
         f"{'today predicts tomorrow' if dr['significant'] else 'today does not predict tomorrow'} at 5 %."),
    ]
    return {"symbol": p.symbol, "as_of": as_of, "from": p.dates[-len(r)], "to": p.dates[-1], "days": len(r),
            **rep, "reading": reading}


# ============================================================================ tools: the Time Machine
async def _book_weights(ctx: ToolContext, fund: str, as_of: str, days: int,
                        horizon: int) -> tuple[B.FundBook, Universe, dict[str, float], dict[str, Any]]:
    book = B.load_book(ctx, fund)
    if book is None:
        raise ToolError(f"no book for the '{fund}' fund yet: set one with finance_book_set")
    held = book.holdings()
    _check(bool(held), f"the '{fund}' fund holds nothing (all cash): nothing to simulate")
    U = await load_universe(list(held), book.benchmark, book.base_currency, as_of, _need_days(days, horizon))
    val = valuation(book, U)
    weights = {s: v["weight"] for s, v in val["positions"].items()}
    return book, U, weights, val


def valuation(book: B.FundBook, U: Universe) -> dict[str, Any]:
    """The book at the latest closes, in the base currency: values, weights, and cost and unrealised gain wherever the
    average cost is on record (totals cover those positions only and name the ones without a cost)."""
    pos = {}
    total = book.cash
    cost_total = gain_total = 0.0
    no_cost = []
    for p in book.positions:
        if abs(p.quantity) < 1e-12:
            continue
        price_b = U.price_base(p.symbol)
        value = p.quantity * price_b
        total += value
        loc = U.local[p.symbol]
        price = float(loc.raw_close[-1])
        row = {"quantity": p.quantity, "price": M.r4(price), "currency": loc.currency, "price_date": loc.dates[-1],
               "value_base": round(value, 2), "average_price": p.average_price}
        if p.average_price:
            fx = U.fx_last.get(loc.currency, 1.0)
            cost_b = p.quantity * p.average_price * fx
            row.update({"cost_base": round(cost_b, 2), "unrealised_gain_base": round(value - cost_b, 2),
                        "gain_vs_cost": M.r4(price / p.average_price - 1.0)})
            cost_total += cost_b
            gain_total += value - cost_b
        else:
            no_cost.append(p.symbol)
        pos[p.symbol] = row
    for v in pos.values():
        v["weight"] = M.r4(v["value_base"] / total) if total else None
    invested = total - book.cash
    return {"nav": round(total, 2), "cash": round(book.cash, 2), "cash_weight": M.r4(book.cash / total) if total else None,
            "invested": round(invested, 2), "invested_weight": M.r4(invested / total) if total else None,
            "cost_basis_known": round(cost_total, 2), "unrealised_gain_known": round(gain_total, 2),
            "unrealised_gain_pct_of_known_cost": M.r4(gain_total / cost_total) if cost_total else None,
            "positions_without_cost": no_cost, "base_currency": book.base_currency, "fx": U.fx_last,
            "positions": pos}


@finance.tool(risk=Risk.LOW, scope="read", timeout=300, risk_fn=_chart_risk)
async def time_machine(ctx: ToolContext, symbol: str | None = None, weights: dict[str, float] | None = None,
                       fund: str | None = None, horizon_days: int = 21, replays: int = 10000, seed: int = 19,
                       years: float = 3.0, stop: float | None = None, target: float | None = None,
                       stop_pct: float | None = None, target_pct: float | None = None,
                       walk_forward_windows: int = 24, benchmark: str | None = None, as_of: str | None = None,
                       chart: bool = False) -> dict | ToolResult:
    """The Time Machine: replay the next horizon_days thousands of times from real past days, chosen by a regime
    Markov chain (each simulated day draws a real day whose regime is the chain's next state), for one ticker, a set
    of weights, or a fund's book. Reports P(up), P(beat benchmark), median and 5-95 % range, VaR / CVaR, drawdown
    odds, optional stop / target odds, a walk-forward record of the same forecast on past windows, a verdict line
    and the formula rating (Buy / Overweight / Hold / Underweight / Sell, or REVIEW when skill is not shown).
    Give exactly one of symbol, weights or fund. Always state the seed.

    Args:
        symbol: One ticker: a stock (NVDA, TCS.NS), an ETF (GOLDIETF.NS, NIFTYBEES.NS) or a reference series (GC=F gold, INR=X USD/INR). Find it with finance_search first if you only have a name.
        weights: Ticker → fraction of NAV, e.g. {"AAPL": 0.4, "INFY.NS": 0.3}; the rest is cash.
        fund: A fund's name: simulate its current book (see finance_book_get).
        horizon_days: Trading days ahead to simulate (1-252; 21 is about a month).
        replays: Number of simulated paths (100-100,000).
        seed: Random seed; the same seed and data give the same numbers.
        years: Years of history behind the chain and the replay pool (1-9).
        stop: Single ticker only: stop price, in the ticker's currency.
        target: Single ticker only: target price.
        stop_pct: Single ticker only: stop as a fraction below the last close (0.08 = 8 %), if no stop price.
        target_pct: Single ticker only: target as a fraction above the last close, if no target price.
        walk_forward_windows: Past windows to re-run the forecast on (0 to skip, up to 60).
        benchmark: Benchmark ticker. Default: the ticker's market (SPY / ^NSEI / ^BSESN), the fund's own, or the first weight's market. For a commodity ETF the underlying is often the fairer yardstick, e.g. GC=F for a gold ETF (converted to the ETF's currency).
        as_of: Analysis date YYYY-MM-DD (default today). Nothing after it is used.
        chart: Also save a fan chart PNG of the replays.
    """
    _check(sum(x is not None for x in (symbol, weights, fund)) == 1, "give exactly one of symbol, weights or fund")
    _sim_args(horizon_days, replays, seed)
    _check(0 <= walk_forward_windows <= 60, "walk_forward_windows must be between 0 and 60")
    days = _train_days(years)
    as_of = D.as_of_date(as_of)
    wf_replays = 1000
    label = f"{horizon_days} trading days"
    if symbol is not None:
        inst = D.resolve_symbol(symbol)
        own = await D.load_prices(inst, as_of)  # the quote's own currency and market, not the suffix's guess
        U = await load_universe([inst.symbol], benchmark or own.market.benchmark, own.currency, as_of,
                                _need_days(M.MIN_HISTORY, horizon_days))
        a, b = U.prices[inst.symbol], U.prices[U.benchmark]
        last = float(a.raw_close[-1])
        if stop is None and stop_pct is not None:
            _check(0 < stop_pct < 1, "stop_pct must be between 0 and 1")
            stop = round(last * (1 - stop_pct), 4)
        if target is None and target_pct is not None:
            _check(target_pct > 0, "target_pct must be positive")
            target = round(last * (1 + target_pct), 4)
        _check((stop is None) == (target is None), "give both a stop and a target, or neither")
        try:
            res = await asyncio.to_thread(asset_run, a, b, horizon=horizon_days, replays=replays, seed=seed,
                                          train_days=days, windows=walk_forward_windows, wf_replays=wf_replays,
                                          stop=stop, target=target)
        except M.FinMathError as e:
            raise ToolError(f"{inst.symbol}: {e}") from e
        subject, ccy, fname = inst.symbol, a.currency, None
        levels = [("stop", stop / last - 1), ("target", target / last - 1)] if stop is not None else None
    else:
        if fund is not None:
            fname = B.fund_name(fund)
            book, U, w, _ = await _book_weights(ctx, fname, as_of, days, horizon_days)
            rf = book.risk_free_rate
            subject = f"{fname} fund"
        else:
            fname = None
            _check(bool(weights), "weights must name at least one ticker")
            w = {D.resolve_symbol(s).symbol: float(x) for s, x in weights.items()}
            _check(all(x >= 0 for x in w.values()) and 0 < sum(w.values()) <= 1.0 + 1e-6,
                   "weights must be non-negative and add up to at most 1 (the rest is cash)")
            first = D.resolve_symbol(next(iter(w)))
            bench = benchmark or first.market.benchmark
            base = (await D.load_prices(bench, as_of)).currency
            U = await load_universe(list(w), bench, base, as_of, _need_days(M.MIN_HISTORY, horizon_days))
            rf = 0.0
            subject = "the weights"
        _check(stop is None and target is None and stop_pct is None and target_pct is None,
               "stop and target apply to a single ticker only")
        try:
            res = await asyncio.to_thread(fund_run, U, w, horizon=horizon_days, replays=replays, seed=seed,
                                          train_days=days, windows=walk_forward_windows, wf_replays=wf_replays, rf=rf)
        except M.FinMathError as e:
            raise ToolError(str(e)) from e
        ccy, levels = U.base, None
        res["chain"] = {k: res["chain"][k] for k in ("current_state", "next_day_distribution", "tests")}
    summary = res.pop("summary")
    bench_med = res.pop("bench_median_path")
    out = {"subject": subject, "as_of": as_of, "benchmark": U.benchmark, "currency": ccy, "horizon_days": horizon_days,
           "replays": replays, "seed": seed, "outcomes": _compact(summary), **res,
           "walk_forward": _wf_compact(res.get("walk_forward")), "note": NOT_ADVICE + f" Repeat with seed {seed}."}
    if not chart:
        return out
    target_path = _chart_target(ctx, fname, f"{as_of}-{re.sub(r'[^a-z0-9]+', '-', subject.lower())}-time-machine")
    await asyncio.to_thread(
        fan_chart, target_path, summary["bands"], f"Time Machine: {subject}",
        f"{replays:,} replays over {label} from {as_of}, seed {seed}; P(beat {U.benchmark}) "
        f"{_pp(summary.get('p_beat_benchmark'))}", bench_median=bench_med, bench_label=U.benchmark, levels=levels)
    return await O.produced(ctx, target_path, {"result": out}, display=f"Time Machine: {subject}, {res['rating']}")


# ============================================================================ tools: construction
@finance.tool(risk=Risk.LOW, scope="read", timeout=180)
async def optimize(ctx: ToolContext, symbols: list[str], method: METHODS = "risk_parity", max_weight: float = 0.25,
                   years: float = 3.0, base_currency: Literal["USD", "INR"] | None = None,
                   as_of: str | None = None) -> dict:
    """Long-only target weights for a set of tickers from their daily returns (Ledoit-Wolf shrunk covariance):
    risk_parity (equal risk contributions), min_variance (lowest volatility), inverse_vol, or equal. Every weight is
    capped at max_weight (the excess is shared out by weight). Reports each weight, its share of portfolio risk and
    the portfolio's historical volatility. No expected returns are guessed.

    Args:
        symbols: 2-25 tickers (US and Indian can mix; returns are converted to the base currency).
        method: risk_parity, min_variance, inverse_vol or equal.
        max_weight: Largest weight per ticker as a fraction (0.25 = 25 %).
        years: Years of daily returns behind the covariance (1-9).
        base_currency: USD or INR. Default: the first ticker's currency.
        as_of: Analysis date YYYY-MM-DD (default today).
    """
    _check(0 < max_weight <= 1, "max_weight must be between 0 and 1")
    days = _train_days(years)
    as_of = D.as_of_date(as_of)
    insts = _symbols(symbols)
    _check(len(insts) >= 2, "give at least two tickers to weigh against each other")
    base = base_currency or insts[0].market.currency
    U = await load_universe([i.symbol for i in insts], D.market_for(base).benchmark, base, as_of, 60)
    syms = [i.symbol for i in insts]
    R = np.column_stack([U.prices[s].returns()[-days:] for s in syms])
    try:
        res = await asyncio.to_thread(M.optimise, R, method, max_weight)
    except M.FinMathError as e:
        raise ToolError(str(e)) from e
    return {
        "as_of": as_of, "method": method, "max_weight": max_weight, "base_currency": base,
        "days": int(R.shape[0]), "from": U.dates[-R.shape[0] - 1], "to": U.dates[-1],
        "weights": {s: M.r4(float(x)) for s, x in zip(syms, res["weights"])},
        "risk_contributions": {s: M.r4(float(x)) for s, x in zip(syms, res["risk_contributions"])},
        "asset_volatility": {s: M.r4(float(x)) for s, x in zip(syms, res["asset_volatility"])},
        "portfolio_volatility": M.r4(res["volatility"]), "covariance_shrinkage": M.r4(res["shrinkage"]),
        "note": "Weights from the covariance of past daily returns only; no return forecast goes in. Run "
                "finance_time_machine with these weights to see the simulated outcomes.",
    }


# ============================================================================ tools: the book
class PositionIn(BaseModel):
    symbol: str = Field(description="Ticker, e.g. AAPL or RELIANCE.NS")
    quantity: float = Field(description="Units held")
    average_price: float | None = Field(
        default=None, description="Average cost per unit in the ticker's currency, only if the user stated it. Leave "
                                  "it out when unknown; never fill it with today's price.")


@finance.tool(risk=Risk.LOW, scope="read", timeout=120)
async def book_get(ctx: ToolContext, fund: str = "main", as_of: str | None = None) -> dict:
    """The fund's book valued at the latest closes: NAV, cash, each holding's quantity, price, value and weight in
    the base currency, gain against cost, plus the limits, benchmark and horizon. Says plainly when no book exists.

    Args:
        fund: Fund name (default "main").
        as_of: Value the book at closes up to this date YYYY-MM-DD (default today).
    """
    fund = B.fund_name(fund)
    book = B.load_book(ctx, fund)
    if book is None:
        return {"fund": fund, "exists": False,
                "note": "No book yet. Create one with finance_book_set (base currency, benchmark, cash, positions)."}
    as_of = D.as_of_date(as_of)
    out: dict[str, Any] = {"fund": fund, "exists": True, "path": f"shared/fund/{fund}/book.json",
                           "book": book.model_dump()}
    if book.holdings():
        U = await load_universe(list(book.holdings()), book.benchmark, book.base_currency, as_of, 2)
        out["valuation"] = {"as_of": as_of, **valuation(book, U)}
    else:
        out["valuation"] = {"as_of": as_of, "nav": book.cash, "cash": book.cash, "positions": {},
                            "base_currency": book.base_currency}
    return out


@finance.tool(risk=Risk.MEDIUM, scope="write", timeout=120)
async def book_set(ctx: ToolContext, fund: str = "main", base_currency: Literal["USD", "INR"] | None = None,
                   cash: float | None = None, positions: list[PositionIn] | None = None,
                   replace_positions: bool = True, benchmark: str | None = None,
                   limits: dict[str, Any] | None = None, risk_free_rate: float | None = None,
                   horizon_days: int | None = None) -> dict:
    """Create or update a paper fund's book in shared/fund/<fund>/book.json. Tickers are checked against real
    prices before saving. Only what you pass changes. This records holdings; it never trades.

    Args:
        fund: Fund name: lowercase letters, digits, '-' or '_' (default "main").
        base_currency: USD or INR. New funds default to USD.
        cash: Uninvested cash in the base currency.
        positions: Holdings as [{"symbol", "quantity", "average_price"}].
        replace_positions: True replaces all holdings with `positions`; False merges them in (a quantity of 0 removes one).
        benchmark: Benchmark ticker. Default for a new fund: SPY for USD, ^NSEI (NIFTY 50) for INR.
        limits: Any of cash_buffer_pct, max_position_pct, min_trade_value, max_turnover_pct, max_var_pct, max_beta, blocked (list), allow_short, fractional.
        risk_free_rate: Annual risk-free rate as a decimal, for Sharpe, Sortino and alpha.
        horizon_days: Default holding horizon in trading days for reviews (1-252).
    """
    fund = B.fund_name(fund)
    current = B.load_book(ctx, fund)
    data = current.model_dump() if current else {"name": fund}
    if base_currency:
        data["base_currency"] = base_currency
        if current is None and not benchmark:
            data["benchmark"] = D.market_for(base_currency).benchmark
    if benchmark:
        data["benchmark"] = benchmark
    if cash is not None:
        _check(cash >= 0, "cash cannot be negative")
        data["cash"] = cash
    if positions is not None:
        new = [p.model_dump() if isinstance(p, BaseModel) else dict(p) for p in positions]
        if replace_positions:
            data["positions"] = [p for p in new if p.get("quantity")]
        else:
            merged = {D.resolve_symbol(p["symbol"]).symbol: p for p in data.get("positions", [])}
            for p in new:
                sym = D.resolve_symbol(p["symbol"]).symbol
                if not p.get("quantity"):
                    merged.pop(sym, None)
                else:
                    merged[sym] = {**p, "symbol": sym}
            data["positions"] = list(merged.values())
    if limits:
        unknown = set(limits) - set(B.Limits.model_fields)
        _check(not unknown, f"unknown limit(s) {sorted(unknown)}; known: {sorted(B.Limits.model_fields)}")
        data["limits"] = {**(data.get("limits") or {}), **limits}
    if risk_free_rate is not None:
        _check(-0.05 <= risk_free_rate <= 0.5, "risk_free_rate is a decimal, e.g. 0.065 for 6.5 %")
        data["risk_free_rate"] = risk_free_rate
    if horizon_days is not None:
        data["horizon_days"] = horizon_days
    try:
        book = B.normalise_book(B.FundBook.model_validate(data))
    except ValidationError as e:
        raise ToolError(f"the book does not validate: {e}") from e
    symbols = [p.symbol for p in book.positions] + [book.benchmark]
    loaded = await D.load_many(symbols, D.today_iso())
    for p in book.positions:
        _check(loaded[p.symbol].currency in ("USD", "INR"), f"{p.symbol} is not quoted in USD or INR")
        kind = (await D.instrument_profile(p.symbol, loaded[p.symbol]))["type"]
        _check(kind not in D.NOT_HOLDINGS, f"{p.symbol} is {D.NOT_HOLDINGS.get(kind)}, not something a fund can hold; "
                                           "hold a stock or an ETF that tracks it instead")
    path = B.save_book(ctx, book)
    return {"fund": fund, "saved": O.vpath(ctx, path), "book": book.model_dump(),
            "note": "Recorded on paper. Nothing was bought or sold."}


# ============================================================================ tools: rebalancing and the risk committee
async def plan_rebalance(ctx: ToolContext, book: B.FundBook, *, as_of: str, method: str, days: int, horizon: int,
                         replays: int, seed: int, add: list[str] | None = None, remove: list[str] | None = None,
                         target_weights: dict[str, float] | None = None, windows: int = 24) -> dict[str, Any]:
    """Target weights → trades → simulated current vs proposed fund → risk committee. Shared by rebalance and the
    review. Weights are of the invested part (NAV minus the cash buffer)."""
    held = book.holdings()
    universe = list(dict.fromkeys(list(held) + [D.resolve_symbol(s).symbol for s in add or []]))
    for s in remove or []:
        sym = D.resolve_symbol(s).symbol
        if sym in universe:
            universe.remove(sym)
    if target_weights:
        target = {D.resolve_symbol(s).symbol: float(x) for s, x in target_weights.items() if x > 0}
        _check(bool(target), "target_weights must give at least one positive weight")
        universe = list(dict.fromkeys(universe + list(target)))
    _check(bool(universe) or bool(held), "nothing to rebalance: the book is empty and no tickers were added")
    U = await load_universe(list(dict.fromkeys(universe + list(held))), book.benchmark, book.base_currency,
                            as_of, _need_days(M.MIN_HISTORY, horizon))
    lim = book.limits.model_dump()
    cap = lim["max_position_pct"] / 100 / (1 - lim["cash_buffer_pct"] / 100)  # the NAV cap, as a share of investable
    names = list(target) if target_weights else universe
    binding = cap * len(names) < 1.0 - 1e-9
    if not target_weights:
        if len(universe) == 1:
            target = {universe[0]: 1.0}
        else:
            R = np.column_stack([U.prices[s].returns()[-days:] for s in universe])
            # When the cap cannot hold the whole book anyway, show the method's own weights rather than letting the
            # cap flatten them into equal slices.
            opt = await asyncio.to_thread(M.optimise, R, method, 1.0 if binding else min(1.0, cap))
            target = {s: float(x) for s, x in zip(universe, opt["weights"]) if x > 0}
    total = sum(target.values())
    target = {s: x / total for s, x in target.items()}
    prices_b = {s: U.price_base(s) for s in set(target) | set(held)}
    plan = M.rebalance_plan(held, prices_b, book.cash, target, lim)
    notes = []
    if binding:
        notes.append(f"max_position_pct {lim['max_position_pct']:g} % lets {len(names)} holding(s) take at most "
                     f"{len(names) * lim['max_position_pct']:g} % of NAV, so each sits at or near the cap and the "
                     f"target weights cannot all be met; {plan['idle_cash']:,.2f} {book.base_currency} stays idle. "
                     "Add holdings or raise max_position_pct for the weights to matter.")
    plan["notes"] = notes
    nav = plan["nav"]
    w_now = {s: q * prices_b[s] / nav for s, q in held.items()}
    w_new = {s: float(x) for s, x in plan["weights_after"].items()}
    kw = {"horizon": horizon, "replays": replays, "seed": seed, "train_days": days, "windows": windows,
          "wf_replays": 1000, "rf": book.risk_free_rate}
    now_run = await asyncio.to_thread(fund_run, U, w_now, **kw) if w_now else None
    new_run = await asyncio.to_thread(fund_run, U, w_new, **kw) if w_new else None
    metrics = {}
    if new_run:
        metrics = {"var95": new_run["summary"]["var95"], "beta": new_run["history"].get("beta")}
    committee = M.risk_committee(plan["trades"], held, prices_b, book.cash, lim, metrics)
    return {"universe": U, "target_weights": {s: M.r4(x) for s, x in target.items()}, "plan": plan,
            "current": now_run, "proposed": new_run, "committee": committee}


def _side_by_side(cur: dict | None, new: dict | None) -> dict[str, Any]:
    keys = ("p_up", "p_beat_benchmark", "expected_return", "median_return", "p5_return", "p95_return", "var95",
            "cvar95", "median_max_drawdown", "p_drawdown_10")
    return {k: {"current": (cur or {}).get("summary", {}).get(k), "proposed": (new or {}).get("summary", {}).get(k)}
            for k in keys}


@finance.tool(risk=Risk.LOW, scope="read", timeout=600,
              risk_fn=lambda a: Risk.MEDIUM if a.get("save") else Risk.LOW)
async def rebalance(ctx: ToolContext, fund: str = "main", method: METHODS = "risk_parity",
                    add_symbols: list[str] | None = None, remove_symbols: list[str] | None = None,
                    target_weights: dict[str, float] | None = None, years: float = 3.0,
                    horizon_days: int | None = None, replays: int = 5000, seed: int = 19, as_of: str | None = None,
                    save: bool = False) -> dict:
    """Propose a paper rebalance of a fund: target weights (from the optimiser, or yours), whole-share trades under
    the fund's limits, the current and proposed fund through the Time Machine on the same seed, and the risk
    committee's PASS / BLOCK on every trade and on turnover, simulated VaR and beta, with reasons. Never trades.

    Args:
        fund: Fund name (default "main").
        method: Optimiser for the target weights: risk_parity, min_variance, inverse_vol or equal.
        add_symbols: Tickers to consider adding to the holdings.
        remove_symbols: Holdings to sell out of.
        target_weights: Your own target weights (ticker → fraction of the invested part) instead of the optimiser.
        years: Years of history behind the covariance and the chain (1-9).
        horizon_days: Simulation horizon in trading days (default: the fund's).
        replays: Replays per simulated fund (100-100,000).
        seed: Random seed, the same for current and proposed so they differ only by their weights.
        as_of: Analysis date YYYY-MM-DD (default today).
        save: Also save the proposal as JSON in shared/fund/<fund>/proposals/.
    """
    fund = B.fund_name(fund)
    book = B.load_book(ctx, fund)
    if book is None:
        raise ToolError(f"no book for the '{fund}' fund yet: set one with finance_book_set")
    horizon = horizon_days or book.horizon_days
    _sim_args(horizon, replays, seed)
    as_of = D.as_of_date(as_of)
    try:
        r = await plan_rebalance(ctx, book, as_of=as_of, method=method, days=_train_days(years), horizon=horizon,
                                 replays=replays, seed=seed, add=add_symbols, remove=remove_symbols,
                                 target_weights=target_weights, windows=12)
    except M.FinMathError as e:
        raise ToolError(str(e)) from e
    out = {"fund": fund, "as_of": as_of, "base_currency": book.base_currency, "benchmark": book.benchmark,
           "method": "your target weights" if target_weights else method, "horizon_days": horizon, "seed": seed,
           "target_weights": r["target_weights"], **{k: v for k, v in r["plan"].items() if k != "positions_after"},
           "simulated": _side_by_side(r["current"], r["proposed"]),
           "ratings": {"current": (r["current"] or {}).get("rating"), "proposed": (r["proposed"] or {}).get("rating")},
           "risk_committee": r["committee"],
           "note": "Paper proposal only. Nothing was bought or sold; placing orders is outside this agent."}
    if save:
        O.require_write(ctx)
        path = B.fund_dir(ctx, fund) / "proposals" / f"{as_of}-rebalance.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        B.write_json(path, out)
        out["saved"] = O.vpath(ctx, path)
    return out


# ============================================================================ tools: the ledger
async def settle_pending(ctx: ToolContext, fund: str) -> dict[str, Any]:
    """Settle every pending call whose holding window has fully traded; returns what happened."""
    entries = B.load_ledger(ctx, fund)
    pending = [e for e in entries if e.get("status") == "pending"]
    if not pending:
        return {"settled": 0, "still_pending": 0, "failed": []}
    today = D.today_iso()
    groups: dict[tuple[str, str], list[dict]] = {}
    for e in pending:
        groups.setdefault((e.get("base_currency") or e.get("currency") or "USD", e["benchmark"]), []).append(e)
    settled, failed = 0, []
    for (ccy, bench), group in groups.items():
        syms = sorted({s for e in group for s in (e.get("weights") or {e["symbol"]: 1})} | {bench})
        try:
            local = await D.load_many(syms, today)
            fx = {c: await D.load_fx(c, ccy, today) for c in {p.currency for p in local.values()}}
            closes = {s: (p.dates, p.close) for s, p in
                      ((s, D.convert(p, fx[p.currency], ccy)) for s, p in local.items())}
        except ToolError as ex:
            failed += [{"symbol": e["symbol"], "as_of": e["as_of"], "reason": str(ex)} for e in group]
            continue
        for e in group:
            res = B.settle_entry(e, closes)
            if res is not None:
                e["status"], e["outcome"] = "settled", res
                settled += 1
    if settled:
        B.save_ledger(ctx, fund, entries)
    return {"settled": settled, "still_pending": sum(1 for e in entries if e.get("status") == "pending"),
            "failed": failed}


@finance.tool(risk=Risk.MEDIUM, scope="write", timeout=300,
              risk_fn=lambda a: Risk.MEDIUM if a.get("settle", True) else Risk.LOW)
async def decisions(ctx: ToolContext, fund: str = "main", settle: bool = True, last: int = 15) -> dict:
    """The fund's decision ledger and track record. With settle, every pending call whose holding window has fully
    traded is scored first: its return from the first close after the call, alpha against the benchmark, whether
    the direction was right, its Brier contribution and whether the outcome fell inside the predicted 5-95 % band.

    Args:
        fund: Fund name (default "main").
        settle: Score pending calls whose windows have traded before reporting.
        last: How many of the latest calls to list (0-100).
    """
    _check(0 <= last <= 100, "last must be between 0 and 100")
    fund = B.fund_name(fund)
    done = await settle_pending(ctx, fund) if settle else None
    entries = B.load_ledger(ctx, fund)
    keep = ("symbol", "kind", "as_of", "horizon_days", "rating", "p_beat", "expected_excess", "p5", "p95", "status",
            "outcome")
    return {"fund": fund, "path": f"shared/fund/{fund}/decisions.json", "settlement": done,
            "track_record": B.track_record(entries),
            "latest": [{k: e.get(k) for k in keep if k in e} for e in entries[-last:]] if last else []}


# ============================================================================ the fund review (whole pipeline, one call)
def _ledger_entry(symbol: str, kind: str, run: dict, as_of: str, horizon: int, U: Universe, seed: int,
                  weights: dict[str, float] | None = None) -> dict[str, Any]:
    s = run["summary"]
    # Dated by the last close behind the call: a review re-run before the next session is the same call.
    e = {"symbol": symbol, "kind": kind, "as_of": run["last_date"],
         "horizon_days": horizon, "rating": run["rating"], "reason": run["rating_reason"],
         "p_beat": s.get("p_beat_benchmark"), "p_up": s["p_up"], "expected_excess": s.get("expected_excess_return"),
         "p5": s["p5_return"], "p95": s["p95_return"], "benchmark": U.benchmark, "base_currency": U.base,
         "seed": seed}
    if weights:
        e["weights"] = weights
    return e


def _review_markdown(doc: dict[str, Any], chart_path: str | None) -> str:
    f, cur, new = doc["fund"], doc["current"], doc.get("proposed")
    ccy = doc["base_currency"]
    L = [f"# {f['name']} fund review — {doc['as_of']}", "",
         (f"Base currency {ccy} · benchmark {doc['benchmark']} · horizon {doc['horizon_days']} trading days · "
          f"{doc['replays']:,} replays · seed {doc['seed']} · prices through {cur['last_date']}."), "",
         "## Summary", "",
         f"**Fund rating: {cur['rating']}** — {cur['rating_reason']}.", "", cur["verdict"], ""]
    v = doc.get("valuation") or {}
    if v:
        line = (f"NAV {_money(v['nav'], ccy)}: cash {_money(v['cash'], ccy)} ({_pp(v['cash_weight'])}), invested "
                f"{_money(v['invested'], ccy)} ({_pp(v['invested_weight'])}).")
        if v.get("cost_basis_known"):
            line += (f" Unrealised gain on positions with a recorded cost: {_money(v['unrealised_gain_known'], ccy)} "
                     f"({_pct(v['unrealised_gain_pct_of_known_cost'])} of {_money(v['cost_basis_known'], ccy)}).")
        if v.get("positions_without_cost"):
            line += f" No cost on record for {', '.join(v['positions_without_cost'])}."
        L += [line, ""]
    rows = []
    for k, label in (("p_up", "P(up)"), ("p_beat_benchmark", f"P(beat {doc['benchmark']})"),
                     ("expected_return", "Expected return"), ("median_return", "Median return"),
                     ("p5_return", "5th percentile"), ("p95_return", "95th percentile"), ("var95", "VaR 95 %"),
                     ("cvar95", "CVaR 95 %"), ("median_max_drawdown", "Median max drawdown"),
                     ("p_drawdown_10", "P(drawdown ≥ 10 %)")):
        fmt = _pp if k.startswith("p_") or k in ("var95", "cvar95") else _pct  # VaR / CVaR are loss sizes
        rows.append([label, fmt(cur["summary"].get(k)), fmt(new["summary"].get(k)) if new else ""])
    L += [O.md_table(["", "Current book", f"Proposed ({doc['method']})" if new else ""], rows), ""]
    if chart_path:
        L += [f"![Time Machine fan chart]({chart_path})", ""]
    L += ["## Holdings", ""]
    hrows = []
    for h in doc["holdings"]:
        s = h.get("summary") or {}
        hrows.append([h["symbol"], _pp(h.get("weight")), _money(h.get("price"), h.get("currency", "")),
                      _pct(h.get("return_1y")), _pp(h.get("volatility")), h.get("beta"),
                      _pp(s.get("p_beat_benchmark")),
                      f"{_pct(s.get('median_return'))} ({_pct(s.get('p5_return'))} to {_pct(s.get('p95_return'))})",
                      h.get("rating", "n/a"), h.get("error") or h.get("rating_reason", "")])
    L += [O.md_table(["Symbol", "Weight", "Price", "1y return", "Volatility", "Beta", "P(beat)", "Median (5-95 %)",
                      "Rating", "Why"], hrows), ""]
    ch = cur["chain"]
    t = ch["tests"]
    L += ["## Market regime (benchmark Markov chain)", "",
          f"Today's state: **{ch['current_state']}**. Expected run of each volatility level (days): " +
          ", ".join(f"{k} {v}" for k, v in ch["volatility_level_expected_run_days"].items()) + ".", "",
          (f"Memory tests: volatility spells p = {t['volatility_memory']['p_value']} (permutation, "
           f"{t['volatility_memory']['lag_days']}-day lag), direction p = {t['direction']['p_value']} (chi-square); "
           "significant below 0.05."), ""]
    wf = cur.get("walk_forward") or {}
    if wf.get("windows"):
        L += ["## Model record (walk-forward)", "",
              (f"{wf['windows']} past windows of {wf['horizon_days']} days: Brier {wf['brier']} (coin flip 0.25; "
               f"better than a coin flip with p = {wf['skill_p_value']}, "
               f"{'significant' if wf['skill_significant'] else 'not significant'}), 5-95 % band held the outcome in "
               f"{_pp(wf['band_coverage_90'])} of windows (should be about 90 %), directional hit rate "
               f"{_pp(wf.get('directional_hit_rate'))} over {wf['directional_calls']} calls."), ""]
    tr = doc["track_record"]
    L += ["## Track record (settled calls)", "",
          f"{tr['settled']} settled, {tr['pending']} pending, {tr['review_calls']} REVIEW." +
          (f" Brier {tr['brier']}, band coverage {_pp(tr.get('band_coverage_90'))}." if tr.get("brier") is not None
           else ""), ""]
    if tr.get("by_rating"):
        L += [O.md_table(["Rating", "Calls", "Mean alpha", "Direction hit rate"],
                         [[r, v["count"], _pct(v["mean_alpha"]), _pp(v["direction_hit_rate"])]
                          for r, v in tr["by_rating"].items()]), ""]
    if doc.get("rebalance"):
        rb = doc["rebalance"]
        L += [f"## Proposed trades (paper only) — risk committee: {rb['committee']['status']}", "",
              f"Target weights ({doc['method']}): " +
              ", ".join(f"{s} {_pp(w)}" for s, w in rb["target_weights"].items()) +
              ". After the trades: " + ", ".join(f"{s} {_pp(w)}" for s, w in rb["plan"]["weights_after"].items()) +
              f" of NAV; {_money(rb['plan']['idle_cash'], ccy)} idle above the cash buffer.", ""]
        L += [f"> {n}" for n in rb["plan"].get("notes") or []] + ([""] if rb["plan"].get("notes") else [])
        if rb["plan"]["trades"]:
            L += [O.md_table(["Side", "Symbol", "Quantity", "Price", "Value", "Status", "Reasons"],
                             [[t["side"], t["symbol"], t["quantity"], _money(t["price"]), _money(t["value"], ccy),
                               t["status"], "; ".join(t["reasons"])] for t in rb["committee"]["trades"]]), ""]
        else:
            L += ["No trades: the book already matches the target within the limits.", ""]
        L += [O.md_table(["Check", "Value", "Limit", "Status"],
                         [[c["check"], c["value"], c["limit"], c["status"]] for c in rb["committee"]["checks"]]), ""]
    ev = [h for h in doc["holdings"] if (h.get("events") or {}).get("flag")]
    if ev:
        L += ["## Results announcements that can fall inside the horizon", ""]
        for h in ev:
            e = h["events"]
            if e.get("pending"):
                detail = "; ".join(
                    f"results for the quarter ending {x['quarter_end']} are not in the data yet and are due by "
                    f"{x['due_by']}" + (", inside the horizon" if x["within_horizon"] == "deadline" else
                                        " (the quarter ends inside the horizon)") for x in e["pending"])
            else:
                lo, hi = e.get("estimate_window") or ("?", "?")
                detail = f"last release {e.get('last_release')}, next estimated {e.get('estimated_next')} ({lo} to {hi})"
            L.append(f"- {h['symbol']}: {detail}. Rule: {e.get('rule')}.")
        L.append("")
    fl = [h for h in doc["holdings"] if h.get("fundamentals")]
    if fl:
        L += ["## Latest quarter per holding", ""]
        frows = []
        for h in fl:
            q = h["fundamentals"]
            end = f"{q.get('period_end')} (stale)" if q.get("stale") else q.get("period_end")
            frows.append([h["symbol"], end, _money(q.get("revenue"), q.get("currency") or ""),
                          q.get("revenue_yoy_pct"), q.get("net_margin_pct"), q.get("eps_diluted"), q.get("source")])
        L += [O.md_table(["Symbol", "Quarter end", "Revenue", "Revenue YoY %", "Net margin %", "EPS", "Source"], frows),
              ""]
    etfs = [h for h in doc["holdings"] if h.get("etf")]
    if etfs:
        L += ["## ETFs held", "", O.md_table(
            ["Symbol", "Name", "Issuer", "Underlying", "Asset class", "Listed on NSE"],
            [[h["symbol"], h["etf"].get("name"), h["etf"].get("issuer"), h["etf"].get("underlying"),
              h["etf"].get("asset_class"), h["etf"].get("listed")] for h in etfs]), ""]
    L += ["## Method", "",
          ("Prices: Yahoo Finance daily bars (adjusted for splits and dividends), converted to the base currency at "
           "each day's USD/INR close and kept to the days every market traded. The regime Markov chain has six "
           "states (calm / normal / stressed volatility x up / down day); each replay steps the chain and draws a "
           "real past day in the new state, so holdings move together as they did. Ratings come from a formula: "
           "P(beat the benchmark) within 5 points of 50 % is Hold; a directional rating also needs a walk-forward "
           "Brier score significantly below a coin flip's 0.25 (one-sided t-test, p < 0.05), else REVIEW. Every "
           "figure is reproducible with the same data and seed."), "",
          NOT_ADVICE, ""]
    return "\n".join(L)


@finance.tool(risk=Risk.MEDIUM, scope="write", timeout=900)
async def fund_review(ctx: ToolContext, fund: str = "main", as_of: str | None = None, horizon_days: int | None = None,
                      method: METHODS = "risk_parity", candidates: list[str] | None = None, replays: int = 10000,
                      seed: int = 19, years: float = 3.0, include_fundamentals: bool = True,
                      report: bool = True) -> dict | ToolResult:
    """Run the whole review in one call, in fixed order: settle past calls → prices and facts per holding → the
    benchmark's regime chain → the Time Machine for every holding and for the fund (with walk-forward records) →
    formula ratings → optimiser target weights and paper trades → the risk committee → record every rating in the
    ledger → a report (Markdown + Word + fan chart) in shared/fund/<fund>/reports/. Quote its numbers; do not add any.

    Args:
        fund: Fund name (default "main").
        as_of: Analysis date YYYY-MM-DD (default today). Nothing after it is used.
        horizon_days: Holding horizon in trading days (default: the fund's, usually 21).
        method: Optimiser for the proposed weights: risk_parity, min_variance, inverse_vol or equal.
        candidates: Extra tickers to consider buying.
        replays: Replays per simulation (100-100,000).
        seed: Random seed for every simulation in the review.
        years: Years of history behind the chain, the pool and the covariance (1-9).
        include_fundamentals: Add each holding's latest quarter and results-announcement risk.
        report: Write the report files (Markdown, Word, PNG).
    """
    fund = B.fund_name(fund)
    book = B.load_book(ctx, fund)
    if book is None:
        raise ToolError(f"no book for the '{fund}' fund yet: set one with finance_book_set")
    horizon = horizon_days or book.horizon_days
    _sim_args(horizon, replays, seed)
    days = _train_days(years)
    as_of = D.as_of_date(as_of)
    await ctx.progress("Settling past calls", 5)
    settlement = await settle_pending(ctx, fund)
    held = book.holdings()
    _check(bool(held) or bool(candidates), f"the '{fund}' fund holds only cash: pass candidates to build a proposal")
    await ctx.progress("Loading prices", 15)
    try:
        r = await plan_rebalance(ctx, book, as_of=as_of, method=method, days=days, horizon=horizon, replays=replays,
                                 seed=seed, add=candidates)
    except M.FinMathError as e:
        raise ToolError(str(e)) from e
    U: Universe = r["universe"]
    current = r["current"]
    _check(current is not None, f"the '{fund}' fund holds only cash today; its proposal is in the rebalance section")
    val = valuation(book, U)
    await ctx.progress("Replaying each holding", 45)
    bench = U.prices[U.benchmark]
    holdings = []
    for sym in held:
        a = U.prices[sym]
        h: dict[str, Any] = {"symbol": sym, "weight": val["positions"][sym]["weight"],
                             "price": val["positions"][sym]["price"], "currency": val["positions"][sym]["currency"]}
        try:
            st = M.risk_stats(a.close[-min(len(a), M.TRADING_DAYS + 1):], bench.close[-min(len(a), M.TRADING_DAYS + 1):],
                              book.risk_free_rate)
            h.update({"return_1y": st["total_return"], "volatility": st["volatility"], "beta": st.get("beta")})
            run = await asyncio.to_thread(asset_run, a, bench, horizon=horizon, replays=replays, seed=seed,
                                          train_days=days, windows=24, wf_replays=1000)
            h.update({"summary": _key(run["summary"]), "rating": run["rating"],
                      "rating_reason": run["rating_reason"], "verdict": run["verdict"],
                      "current_state": run["current_state"], "walk_forward": _wf_compact(run["walk_forward"], 0)})
            h["_run"] = run
        except (ToolError, M.FinMathError) as e:
            h["error"] = str(e)
            h["rating"] = M.REVIEW
        if include_fundamentals and not sym.startswith("^"):
            try:
                fa = await D.fundamentals(ctx, sym, as_of, 4)
                if fa.get("type") == "ETF":  # no statements: its NSE listing record, and no results to announce
                    h["etf"] = {k: fa["etf"].get(k) for k in ("name", "issuer", "underlying", "asset_class", "listed")}
                    h["events"] = {"flag": False, "note": "ETF: no company results to announce"}
                    holdings.append(h)
                    continue
                q = fa["quarters"][0] if fa["quarters"] else {}
                h["fundamentals"] = {**{k: q.get(k) for k in ("period_end", "revenue", "revenue_yoy_pct",
                                                              "net_margin_pct", "eps_diluted")},
                                     "currency": fa.get("currency"),
                                     "source": "SEC EDGAR" if fa["source"].startswith("SEC") else "Yahoo"}
                if q.get("period_end") and q["period_end"] < (date.fromisoformat(as_of) - timedelta(days=200)).isoformat():
                    h["fundamentals"]["stale"] = True  # the source stopped updating: say so, don't present it as current
                h["events"] = await D.results_calendar(ctx, sym, as_of, horizon,
                                                       fa if fa["source"].startswith("Yahoo") else None)
            except ToolError as e:
                h["fundamentals_error"] = str(e)
        holdings.append(h)
    await ctx.progress("Recording the calls", 80)
    ledger = [_ledger_entry(f"FUND:{fund}", "fund", current, as_of, horizon, U, seed, current["weights"])]
    for h in holdings:
        if "_run" in h:
            ledger.append(_ledger_entry(h["symbol"], "holding", h.pop("_run"), as_of, horizon, U, seed))
    added, dup = B.record(ctx, fund, ledger)
    tr = B.track_record(B.load_ledger(ctx, fund))
    doc = {
        "fund": {"name": fund, "nav": val["nav"], "cash": val["cash"]}, "as_of": as_of,
        "base_currency": book.base_currency, "benchmark": U.benchmark, "horizon_days": horizon, "replays": replays,
        "seed": seed, "method": method, "current": current, "proposed": r["proposed"], "holdings": holdings,
        "valuation": {k: v for k, v in val.items() if k != "positions"},
        "rebalance": {"plan": r["plan"], "committee": r["committee"], "target_weights": r["target_weights"]},
        "track_record": tr,
    }
    result = {
        "fund": fund, "as_of": as_of, "nav": val["nav"], "base_currency": book.base_currency,
        "benchmark": U.benchmark, "horizon_days": horizon, "seed": seed, "replays": replays,
        "settlement": settlement,
        "fund_rating": current["rating"], "fund_rating_reason": current["rating_reason"],
        "verdict": current["verdict"], "benchmark_state": current["benchmark_state"],
        "chain_tests": current["chain"]["tests"],
        "simulated": _side_by_side(current, r["proposed"]),
        "walk_forward": _wf_compact(current.get("walk_forward"), 0),
        "holdings": [{k: v for k, v in h.items() if k not in ("walk_forward",)} for h in holdings],
        "valuation": {k: v for k, v in val.items() if k != "positions"},
        "proposal": {"method": method, "target_weights": r["target_weights"],
                     "weights_after": r["plan"]["weights_after"], "idle_cash": r["plan"]["idle_cash"],
                     "notes": r["plan"]["notes"],
                     "trades": r["committee"]["trades"], "checks": r["committee"]["checks"],
                     "risk_committee": r["committee"]["status"], "proposed_rating": (r["proposed"] or {}).get("rating")},
        "ledger": {"recorded": added, "already_recorded": dup, "track_record": tr},
        "note": NOT_ADVICE + f" Repeat with seed {seed}.",
    }
    if not report:
        return result
    await ctx.progress("Writing the report", 90)
    O.require_write(ctx)
    rdir = f"shared/fund/{fund}/reports"
    chart = O.ws_output(ctx, f"{rdir}/{as_of}-{fund}-fund-fan", default_name=f"{as_of}-{fund}-fund-fan", ext=".png",
                        overwrite=True)
    await asyncio.to_thread(
        fan_chart, chart, current["summary"]["bands"], f"{fund} fund: {horizon}-day Time Machine",
        f"{replays:,} replays from {as_of}, seed {seed}; P(beat {U.benchmark}) "
        f"{_pp(current['summary'].get('p_beat_benchmark'))}", bench_median=current["bench_median_path"],
        bench_label=U.benchmark)
    md = _review_markdown(doc, O.vpath(ctx, chart))
    md_path = O.ws_output(ctx, f"{rdir}/{as_of}-{fund}-review", default_name=f"{as_of}-{fund}-review", ext=".md",
                          overwrite=True)
    md_path.write_text(md, encoding="utf-8")
    docx_path = md_path.with_suffix(".docx")
    await asyncio.to_thread(O.markdown_to_docx, md, docx_path, title=f"{fund} fund review",
                            subtitle=f"{as_of} · {book.base_currency} · vs {U.benchmark}",
                            image_resolver=O.workspace_image_resolver(ctx))
    arts = [await O.publish(ctx, p) for p in (docx_path, md_path, chart)]
    result["report"] = {"markdown": O.vpath(ctx, md_path), "docx": O.vpath(ctx, docx_path), "chart": O.vpath(ctx, chart)}
    return ToolResult(content=result, artifacts=arts,
                      display=f"{fund} fund review: {current['rating']}, risk committee {r['committee']['status']}")
