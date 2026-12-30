"""Fund Manager math core: pure, deterministic functions with no I/O (leading underscore → not a tool module).

Every number the Fund Manager states comes from here or from `_fin_data` (facts). Nothing in this module calls a
model, reads the clock or touches the network; the same inputs and seed give the same outputs on any machine.

Adapted (copied and changed, never imported) from:
- day-trader-skill, MIT License, Copyright (c) 2026 Jake Schincariol
  (https://github.com/Jakeschincariol/day-trader-skill): the Time Machine replay engine (a pool of real bars as
  ratios to the previous close, scaled onto the current price, stop checked before target), its percentile rule,
  verdict thresholds and notes (trader-timemachine/timemachine.py); the cap-redistributing allocation and the
  whole-share rounding (trader-budget/size.py); per-order PASS/BLOCK checks with reasons (trader-risk/check.py).
  Changed: daily bars instead of 5-minute bars, and the pool is keyed by the state of a regime Markov chain instead
  of the time of day; numpy instead of the standard library.
- TradingAgents, Apache License 2.0, Copyright Tauric Research (https://github.com/TauricResearch/TradingAgents):
  the 5-tier rating scale with a REVIEW sentinel (tradingagents/agents/rating.py), and scoring a call by its
  direction against a benchmark (tradingagents/backtest.py). Changed: the rating is computed from simulated
  probabilities and a walk-forward skill check, never read from model text.

New here: the regime Markov chain and its likelihood-ratio tests, walk-forward calibration (Brier score, band
coverage), Ledoit-Wolf shrinkage and the long-only optimisers (minimum variance, risk parity, inverse volatility).
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np

TRADING_DAYS = 252
COIN_FLIP = 0.05  # verdict thresholds (from the Time Machine): gap from break-even, in probability
STRONG = 0.15
MANY_NEITHER = 0.40
BAND_Q = (0.05, 0.25, 0.5, 0.75, 0.95)
BAND_PATHS = 2000
SAMPLE_PATHS = 40
HIST_BINS = 24
MIN_HISTORY = 250  # trading days needed to fit a chain (about a year)
MIN_SKILL_WINDOWS = 12  # walk-forward windows needed before a directional call is allowed
VOL_LEVELS = ("calm", "normal", "stressed")
DIRECTIONS = ("down", "up")
N_STATES = len(VOL_LEVELS) * len(DIRECTIONS)
STATE_NAMES = [f"{v} {d}" for v in VOL_LEVELS for d in DIRECTIONS]  # index = vol level * 2 + up
RATINGS = ("Buy", "Overweight", "Hold", "Underweight", "Sell")
REVIEW = "REVIEW"
EPS = 1e-9


class FinMathError(ValueError):
    """Inputs the math cannot work with (too little history, impossible constraints)."""


def r4(x: float | None) -> float | None:
    return None if x is None or not math.isfinite(x) else round(float(x), 4)


def pct(sorted_values: np.ndarray, q: float) -> float:
    """The Time Machine's percentile: sorted values at index int(q * n)."""
    n = len(sorted_values)
    return float(sorted_values[min(n - 1, int(q * n))])


# ============================================================================ indicators (verified snapshot)
def indicators(o: np.ndarray, h: np.ndarray, l: np.ndarray, c: np.ndarray) -> dict[str, float | None]:
    """Common indicators at the last bar, from adjusted daily OHLC (oldest first). Deterministic, so the agent quotes
    these instead of describing a chart. SMA/EMA, RSI 14 (Wilder), MACD 12/26/9, Bollinger 20/2, ATR 14 (Wilder)."""
    import pandas as pd

    close = pd.Series(c, dtype=float)
    high, low = pd.Series(h, dtype=float), pd.Series(l, dtype=float)

    def last(s) -> float | None:
        v = s.iloc[-1] if len(s) else float("nan")
        return r4(float(v)) if pd.notna(v) else None

    def sma(n: int) -> float | None:
        return last(close.rolling(n).mean()) if len(close) >= n else None

    def ema(n: int):
        return close.ewm(span=n, adjust=False).mean()

    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    rsi = 100 - 100 / (1 + gain / loss.replace(0, np.nan))
    rsi = rsi.where(loss != 0, 100.0)
    macd = ema(12) - ema(26)
    signal = macd.ewm(span=9, adjust=False).mean()
    mid = close.rolling(20).mean()
    sd = close.rolling(20).std(ddof=0)
    prev = close.shift(1)
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    return {
        "close_10_ema": last(ema(10)) if len(close) >= 10 else None,
        "close_50_sma": sma(50), "close_200_sma": sma(200),
        "rsi_14": last(rsi) if len(close) > 14 else None,
        "macd": last(macd) if len(close) >= 26 else None,
        "macd_signal": last(signal) if len(close) >= 34 else None,
        "macd_hist": last(macd - signal) if len(close) >= 34 else None,
        "boll_mid": last(mid) if len(close) >= 20 else None,
        "boll_upper": last(mid + 2 * sd) if len(close) >= 20 else None,
        "boll_lower": last(mid - 2 * sd) if len(close) >= 20 else None,
        "atr_14": last(atr) if len(close) > 14 else None,
    }


# ============================================================================ risk statistics
def max_drawdown(closes: np.ndarray) -> tuple[float, int, int, int | None]:
    """(drawdown, peak index, trough index, recovery index or None) of a price series."""
    peak = np.maximum.accumulate(closes)
    dd = closes / peak - 1.0
    trough = int(np.argmin(dd))
    peak_i = int(np.argmax(closes[: trough + 1])) if trough else 0
    rec = np.flatnonzero(closes[trough:] >= closes[peak_i])
    recovery = int(trough + rec[0]) if trough and len(rec) else None
    return float(dd[trough]), peak_i, trough, recovery


def risk_stats(closes: np.ndarray, bench: np.ndarray | None = None, rf: float = 0.0) -> dict[str, Any]:
    """Historical risk and return of adjusted closes (oldest first), optionally against a benchmark on the same dates.
    rf is the annual risk-free rate used by Sharpe, Sortino and alpha (0 unless the fund sets one)."""
    if len(closes) < 3:
        raise FinMathError("need at least 3 closes for risk statistics")
    r = closes[1:] / closes[:-1] - 1.0
    n = len(r)
    rf_d = rf / TRADING_DAYS
    sd = float(np.std(r, ddof=1))
    down = np.minimum(r - rf_d, 0.0)
    dd_dev = math.sqrt(float(np.mean(down ** 2))) * math.sqrt(TRADING_DAYS)
    mdd, pk, tr, rec = max_drawdown(closes)
    srt = np.sort(r)
    q05 = pct(srt, 0.05)
    out: dict[str, Any] = {
        "days": n,
        "total_return": r4(closes[-1] / closes[0] - 1.0),
        "cagr": r4((closes[-1] / closes[0]) ** (TRADING_DAYS / n) - 1.0),
        "volatility": r4(sd * math.sqrt(TRADING_DAYS)),
        "sharpe": r4((float(np.mean(r)) - rf_d) / sd * math.sqrt(TRADING_DAYS)) if sd > 0 else None,
        "sortino": r4((float(np.mean(r)) - rf_d) * TRADING_DAYS / dd_dev) if dd_dev > 0 else None,
        "max_drawdown": r4(mdd), "drawdown_peak_index": pk, "drawdown_trough_index": tr,
        "drawdown_recovery_index": rec,
        "var95_1d": r4(-q05), "cvar95_1d": r4(-float(np.mean(r[r <= q05]))),
        "best_day": r4(float(srt[-1])), "worst_day": r4(float(srt[0])),
        "up_days": r4(float(np.mean(r > 0))), "risk_free_rate": rf,
    }
    if bench is not None:
        rb = bench[1:] / bench[:-1] - 1.0
        vb = float(np.var(rb, ddof=1))
        beta = float(np.cov(r, rb, ddof=1)[0, 1] / vb) if vb > 0 else None
        ex = r - rb
        te = float(np.std(ex, ddof=1)) * math.sqrt(TRADING_DAYS)
        out.update({
            "beta": r4(beta),
            "correlation": r4(float(np.corrcoef(r, rb)[0, 1])) if sd > 0 and vb > 0 else None,
            "alpha_annual": r4((float(np.mean(r)) - rf_d - beta * (float(np.mean(rb)) - rf_d)) * TRADING_DAYS)
            if beta is not None else None,
            "tracking_error": r4(te),
            "information_ratio": r4(float(np.mean(ex)) * TRADING_DAYS / te) if te > 0 else None,
            "benchmark_total_return": r4(bench[-1] / bench[0] - 1.0),
            "excess_total_return": r4(closes[-1] / closes[0] - bench[-1] / bench[0]),
        })
    return out


def correlation_matrix(returns: np.ndarray) -> np.ndarray:
    """Pairwise correlations of the columns of a (days x assets) return matrix."""
    return np.corrcoef(returns, rowvar=False) if returns.shape[1] > 1 else np.ones((1, 1))


# ============================================================================ the regime Markov chain
def regime_states(returns: np.ndarray, vol_window: int = 20,
                  cuts: tuple[float, float] | None = None) -> tuple[np.ndarray, tuple[float, float]]:
    """Each day's state from data known at that day's close: the volatility level (trailing `vol_window`-day
    realised volatility against the tercile `cuts`, annualised) times the day's direction (up or not up).
    State = level * 2 + up; days without a full window get -1. Cuts default to the terciles of this series, so a
    walk-forward fit passes its training cuts in."""
    import pandas as pd

    rv = pd.Series(returns, dtype=float).rolling(vol_window).std(ddof=1).to_numpy() * math.sqrt(TRADING_DAYS)
    valid = np.isfinite(rv)
    if cuts is None:
        if valid.sum() < 3:
            raise FinMathError("not enough days to set volatility levels")
        lo, hi = np.quantile(rv[valid], [1 / 3, 2 / 3])
        cuts = (float(lo), float(hi))
    level = np.searchsorted(np.asarray(cuts), np.where(valid, rv, 0.0), side="right")
    states = level * 2 + (returns > 0).astype(int)
    states[~valid] = -1
    return states.astype(int), cuts


def transition_counts(states: np.ndarray, k: int = N_STATES) -> np.ndarray:
    a, b = states[:-1], states[1:]
    ok = (a >= 0) & (b >= 0)
    counts = np.zeros((k, k))
    np.add.at(counts, (a[ok], b[ok]), 1)
    return counts


def transition_matrix(counts: np.ndarray, alpha: float = 1.0) -> np.ndarray:
    """Row-normalised counts with add-alpha (Laplace) smoothing, so no move has probability zero."""
    k = counts.shape[0]
    return (counts + alpha) / (counts.sum(axis=1, keepdims=True) + alpha * k)


def stationary(P: np.ndarray) -> np.ndarray:
    """The long-run share of days in each state: pi with pi P = pi (eigenvector of P' for eigenvalue 1)."""
    vals, vecs = np.linalg.eig(P.T)
    v = np.real(vecs[:, int(np.argmin(np.abs(vals - 1.0)))])
    v = np.clip(v / v.sum(), 0.0, None)
    return v / v.sum()


def _gammainc_upper(a: float, x: float) -> float:
    """Regularised upper incomplete gamma Q(a, x) (series below a+1, continued fraction above; Numerical Recipes)."""
    if x <= 0:
        return 1.0
    gln = math.lgamma(a)
    if x < a + 1.0:
        term = total = 1.0 / a
        ap = a
        for _ in range(10000):
            ap += 1.0
            term *= x / ap
            total += term
            if abs(term) < abs(total) * 1e-15:
                break
        return max(0.0, 1.0 - total * math.exp(-x + a * math.log(x) - gln))
    tiny = 1e-300
    b = x + 1.0 - a
    c = 1.0 / tiny
    d = 1.0 / b
    hh = d
    for i in range(1, 10000):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        d = tiny if abs(d) < tiny else d
        c = b + an / c
        c = tiny if abs(c) < tiny else c
        d = 1.0 / d
        delta = d * c
        hh *= delta
        if abs(delta - 1.0) < 1e-15:
            break
    return min(1.0, math.exp(-x + a * math.log(x) - gln) * hh)


def chi2_sf(x: float, df: int) -> float:
    """P(chi-square with df degrees of freedom > x), without scipy."""
    if df <= 0:
        return 1.0
    return _gammainc_upper(df / 2.0, x / 2.0)


def g2_statistic(counts: np.ndarray) -> tuple[float, int]:
    """Likelihood-ratio (G-squared) statistic of 'tomorrow's state does not depend on today's' on a transition
    table, with df = (rows used - 1) * (columns used - 1)."""
    rows, cols, n = counts.sum(axis=1), counts.sum(axis=0), counts.sum()
    if n <= 0:
        return 0.0, 0
    expected = np.outer(rows, cols) / n
    m = counts > 0
    g2 = float(2.0 * np.sum(counts[m] * np.log(counts[m] / expected[m])))
    return g2, int(((rows > 0).sum() - 1) * ((cols > 0).sum() - 1))


def independence_test(counts: np.ndarray) -> dict[str, Any]:
    """G-squared test against the chi-square distribution. Valid when each day's state depends on that day alone
    (the direction); a small p-value means the chain's memory is real."""
    g2, df = g2_statistic(counts)
    p = chi2_sf(g2, df)
    return {"g2": r4(g2), "df": df, "p_value": r4(p), "significant": bool(p < 0.05), "method": "chi-square"}


def level_counts(states: np.ndarray, lag: int) -> np.ndarray:
    """3 x 3 counts of (volatility level on day t, level on day t + lag)."""
    lv = np.where(states >= 0, states // 2, -1)
    a, b = lv[:-lag], lv[lag:]
    ok = (a >= 0) & (b >= 0)
    c = np.zeros((len(VOL_LEVELS), len(VOL_LEVELS)))
    np.add.at(c, (a[ok], b[ok]), 1)
    return c


def chain_tests(returns: np.ndarray, vol_window: int, counts: np.ndarray, shuffles: int = 199,
                seed: int = 7) -> dict[str, dict[str, Any]]:
    """Memory tests for the fitted chain.

    Volatility: the level comes from a trailing window, so neighbouring days share most of their data and the level
    looks persistent from one day to the next even for shuffled noise (a chi-square test would call any series
    'significant', and a day-to-day permutation test has almost no power). So it compares the level on day t with
    the level `vol_window` days later, whose windows share no returns, and gets its p-value by permutation: shuffle
    the returns, rebuild the states the same way, count how often the shuffled G-squared reaches the observed one,
    p = (k + 1) / (shuffles + 1). A small p means calm and stressed spells really persist (volatility clustering).
    Direction: each day's up / down depends on that day alone, so the exact chi-square test applies."""
    obs, df = g2_statistic(level_counts(regime_states(returns, vol_window)[0], vol_window))
    rng = np.random.default_rng(seed)
    reach = 0
    for _ in range(shuffles):
        st, _ = regime_states(rng.permutation(returns), vol_window)
        if g2_statistic(level_counts(st, vol_window))[0] >= obs - 1e-9:
            reach += 1
    p = (reach + 1) / (shuffles + 1)
    return {
        "volatility_memory": {"g2": r4(obs), "df": df, "lag_days": vol_window, "p_value": r4(p),
                              "significant": bool(p < 0.05), "method": f"permutation ({shuffles} shuffles)"},
        "direction": independence_test(collapse(counts, lambda s: s % 2)),
    }


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for the incomplete beta function (Numerical Recipes)."""
    tiny = 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (tiny if abs(d) < tiny else d)
    h = d
    for m in range(1, 1000):
        m2 = 2 * m
        for aa in (m * (b - m) * x / ((qam + m2) * (a + m2)), -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))):
            d = 1.0 + aa * d
            d = 1.0 / (tiny if abs(d) < tiny else d)
            c = 1.0 + aa / c
            c = tiny if abs(c) < tiny else c
            h *= d * c
        if abs(d * c - 1.0) < 1e-15:
            break
    return h


def betainc(a: float, b: float, x: float) -> float:
    """Regularised incomplete beta I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    lbt = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1.0 - x)
    if x < (a + 1.0) / (a + b + 2.0):
        return math.exp(lbt) * _betacf(a, b, x) / a
    return 1.0 - math.exp(lbt) * _betacf(b, a, 1.0 - x) / b


def t_sf(t: float, df: int) -> float:
    """P(Student's t with df degrees of freedom > t), without scipy."""
    tail = 0.5 * betainc(df / 2.0, 0.5, df / (df + t * t))
    return tail if t > 0 else 1.0 - tail


def collapse(counts: np.ndarray, key) -> np.ndarray:
    """Transition counts of a coarser chain, e.g. key=lambda s: s // 2 (volatility level) or s % 2 (direction)."""
    groups = sorted({key(s) for s in range(counts.shape[0])})
    out = np.zeros((len(groups), len(groups)))
    for i in range(counts.shape[0]):
        for j in range(counts.shape[1]):
            out[groups.index(key(i)), groups.index(key(j))] += counts[i, j]
    return out


def fit_chain(returns: np.ndarray, vol_window: int = 20, alpha: float = 1.0, shuffles: int = 199) -> dict[str, Any]:
    """Fit the 6-state regime chain to daily returns (oldest first) and test it."""
    if len(returns) < MIN_HISTORY:
        raise FinMathError(f"only {len(returns)} daily returns; the chain needs at least {MIN_HISTORY} (about a year)")
    states, cuts = regime_states(returns, vol_window)
    counts = transition_counts(states)
    P = transition_matrix(counts, alpha)
    pi = stationary(P)
    current = int(states[-1])
    return {"states": states, "cuts": cuts, "counts": counts, "P": P, "pi": pi, "current": current,
            "tests": chain_tests(returns, vol_window, counts, shuffles)}


def chain_report(fit: dict[str, Any]) -> dict[str, Any]:
    """The fitted chain as plain numbers for the agent."""
    P, counts, pi = fit["P"], fit["counts"], fit["pi"]
    cur = fit["current"]
    diag = np.diag(P)
    PL = transition_matrix(collapse(counts, lambda s: s // 2))
    return {
        "volatility_level_now": VOL_LEVELS[cur // 2] if cur >= 0 else None,
        "volatility_level_stay_probability": {VOL_LEVELS[i]: r4(PL[i, i]) for i in range(len(VOL_LEVELS))},
        "volatility_level_expected_run_days": {VOL_LEVELS[i]: r4(1.0 / (1.0 - PL[i, i]))
                                               for i in range(len(VOL_LEVELS))},
        "state_names": STATE_NAMES,
        "volatility_cuts_annualised": [r4(c) for c in fit["cuts"]],
        "transitions_counted": int(counts.sum()),
        "days_per_state": {STATE_NAMES[s]: int(counts[s].sum()) for s in range(N_STATES)},
        "transition_matrix": {STATE_NAMES[i]: {STATE_NAMES[j]: r4(P[i, j]) for j in range(N_STATES)}
                              for i in range(N_STATES)},
        "stationary_distribution": {STATE_NAMES[s]: r4(pi[s]) for s in range(N_STATES)},
        "expected_run_days": {STATE_NAMES[s]: r4(1.0 / (1.0 - diag[s])) for s in range(N_STATES)},
        "current_state": STATE_NAMES[cur] if cur >= 0 else None,
        "next_day_distribution": {STATE_NAMES[j]: r4(P[cur, j]) for j in range(N_STATES)} if cur >= 0 else None,
        "tests": fit["tests"],
    }


# ============================================================================ the Time Machine (Markov-keyed replays)
def simulate_draws(states: np.ndarray, P: np.ndarray, start: int, horizon: int, replays: int,
                   seed: int) -> np.ndarray:
    """(replays x horizon) indices of real past days. Each path steps the chain from today's state `start` and, for
    every step, draws one real day whose state is the new state. A state with no days in the pool is never entered.
    Same seed, same draws."""
    k = P.shape[0]
    pools = [np.flatnonzero(states == s) for s in range(k)]
    P = P.copy()
    empty = [s for s in range(k) if len(pools[s]) == 0]
    if len(empty) == k:
        raise FinMathError("the replay pool is empty")
    P[:, empty] = 0.0
    P = P / P.sum(axis=1, keepdims=True)
    cum = np.cumsum(P, axis=1)
    cum[:, -1] = 1.0
    rng = np.random.default_rng(seed)
    if start < 0 or start in empty:  # no state today (a short series): start from the long-run mix
        pi = stationary(P)
        cur = np.searchsorted(np.cumsum(pi), rng.random(replays), side="right").clip(0, k - 1)
    else:
        cur = np.full(replays, start)
    draws = np.empty((replays, horizon), dtype=np.int64)
    for t in range(horizon):
        nxt = np.minimum((rng.random(replays)[:, None] > cum[cur]).sum(axis=1), k - 1)
        for s in np.unique(nxt):
            m = nxt == s
            draws[m, t] = pools[s][rng.integers(0, len(pools[s]), int(m.sum()))]
        cur = nxt
    return draws


def path_summary(values: np.ndarray, bench: np.ndarray | None = None) -> dict[str, Any]:
    """Outcome statistics of simulated growth paths (replays x horizon, 1.0 = today's value)."""
    final = values[:, -1]
    ret = final - 1.0
    srt = np.sort(ret)
    q05 = pct(srt, 0.05)
    peak = np.maximum.accumulate(np.hstack([np.ones((len(values), 1)), values]), axis=1)[:, 1:]
    mdd = np.min(values / peak - 1.0, axis=1)
    mdd = np.minimum(mdd, 0.0)
    smdd = np.sort(mdd)
    out: dict[str, Any] = {
        "replays": len(values), "horizon_days": int(values.shape[1]),
        "p_up": r4(float(np.mean(ret > 0))), "p_down": r4(float(np.mean(ret < 0))),
        "expected_return": r4(float(np.mean(ret))),
        "median_return": r4(pct(srt, 0.5)),
        "p5_return": r4(q05), "p95_return": r4(pct(srt, 0.95)),
        "var95": r4(-q05), "cvar95": r4(-float(np.mean(ret[ret <= q05]))),
        "median_max_drawdown": r4(pct(smdd, 0.5)), "p5_max_drawdown": r4(pct(smdd, 0.05)),
        "p_drawdown_10": r4(float(np.mean(mdd <= -0.10))), "p_drawdown_20": r4(float(np.mean(mdd <= -0.20))),
    }
    if bench is not None:
        bret = bench[:, -1] - 1.0
        ex = np.sort(ret - bret)
        out.update({
            "p_beat_benchmark": r4(float(np.mean(ret > bret))),
            "benchmark_median_return": r4(pct(np.sort(bret), 0.5)),
            "median_excess_return": r4(pct(ex, 0.5)),
            "expected_excess_return": r4(float(np.mean(ex))),
            "p5_excess_return": r4(pct(ex, 0.05)), "p95_excess_return": r4(pct(ex, 0.95)),
        })
    sub = np.sort(values[:BAND_PATHS], axis=0)
    out["bands"] = [[r4(pct(sub[:, j], q)) for q in BAND_Q] for j in range(values.shape[1])]
    lo, hi = pct(srt, 0.01), pct(srt, 0.99)
    w = (hi - lo) / HIST_BINS
    bins = [0] * HIST_BINS
    for x in srt:
        b = int((x - lo) / w) if w > 0 else 0
        if 0 <= b < HIST_BINS:
            bins[b] += 1
    out["histogram"] = {"lo": r4(lo), "hi": r4(hi), "bins": bins}
    out["sample_paths"] = [[r4(v) for v in p] for p in values[:SAMPLE_PATHS]]
    return out


def replay_asset(draws: np.ndarray, ohlc: np.ndarray, entry: float, *, stop: float | None = None,
                 target: float | None = None, side: str = "buy") -> tuple[np.ndarray, dict[str, Any]]:
    """Scale the drawn days' (open, high, low, close) / previous close onto the entry price, day by day.
    Returns (growth paths, stop/target odds). The stop is checked before the target in every bar, so a day that
    touches both counts as the stop (the Time Machine's conservative call). R is +target R at the target, -1 at the
    stop, else the move at the horizon over the risk; a gap through the stop still counts -1R."""
    h, l, c = (ohlc[:, i][draws] for i in (1, 2, 3))
    growth = np.cumprod(c, axis=1)
    if stop is None or target is None:
        return growth, {}
    long = side == "buy"
    risk = (entry - stop) if long else (stop - entry)
    if risk <= 0 or (target <= entry if long else target >= entry):
        raise FinMathError("a buy needs stop < entry < target (a sell the reverse)")
    prev = entry * np.hstack([np.ones((len(draws), 1)), growth[:, :-1]])
    hi, lo = prev * h, prev * l
    stop_hit = (lo <= stop) if long else (hi >= stop)
    tgt_hit = (hi >= target) if long else (lo <= target)
    big = draws.shape[1] + 1
    first_stop = np.where(stop_hit.any(axis=1), stop_hit.argmax(axis=1), big)
    first_tgt = np.where(tgt_hit.any(axis=1), tgt_hit.argmax(axis=1), big)
    is_stop = (first_stop <= first_tgt) & (first_stop < big)
    is_tgt = (first_tgt < first_stop)
    final = entry * growth[:, -1]
    r_target = ((target - entry) if long else (entry - target)) / risk
    move = ((final - entry) if long else (entry - final)) / risk
    R = np.where(is_tgt, r_target, np.where(is_stop, -1.0, move))
    neither = ~(is_stop | is_tgt)
    odds = {
        "stop": stop, "target": target, "side": side, "r_at_target": r4(r_target),
        "p_target": r4(float(np.mean(is_tgt))), "p_stop": r4(float(np.mean(is_stop))),
        "p_neither": r4(float(np.mean(neither))),
        "p_green": r4(float(np.mean(is_tgt | (neither & ((final > entry) if long else (final < entry)))))),
        "avg_R": r4(float(np.mean(R))),
    }
    return growth, odds


def replay_portfolio(draws: np.ndarray, close_ratios: np.ndarray, weights: np.ndarray,
                     cash_weight: float = 0.0) -> np.ndarray:
    """Buy-and-hold value paths of a book: every holding takes its own return from the same drawn day, so the
    holdings move together as they really did (no covariance to estimate). close_ratios is (days x assets)."""
    g = np.ones((len(draws), close_ratios.shape[1]))
    out = np.empty(draws.shape)
    for t in range(draws.shape[1]):
        g *= close_ratios[draws[:, t]]
        out[:, t] = cash_weight + g @ weights
    return out


def replay_series(draws: np.ndarray, ratios: np.ndarray) -> np.ndarray:
    return np.cumprod(ratios[draws], axis=1)


# ============================================================================ verdicts and the rating
def lean(odds: dict[str, Any]) -> tuple[float, float, float] | None:
    """(gap, share, break_even): the target's share of the replays that hit one side, minus the share that breaks
    even at the target's R, 1 / (1 + R). None when nothing hit a side."""
    pt, ps = odds["p_target"], odds["p_stop"]
    if pt + ps <= 0:
        return None
    r = odds.get("r_at_target") or 1.0
    share, even = pt / (pt + ps), 1.0 / (1.0 + r)
    return share - even, share, even


def stop_target_verdict(odds: dict[str, Any], horizon_label: str) -> tuple[str, list[str]]:
    """The Time Machine's verdict line and the notes printed under it."""
    pt, ps = odds["p_target"], odds["p_stop"]
    lv = lean(odds)
    if lv is None:
        line = (f"No replay reached the target or the stop within {horizon_label}: the price at the horizon decides "
                "every one.")
        return line, []
    d, share, even = lv
    r = odds.get("r_at_target") or 1.0
    one_r = abs(r - 1.0) < 0.005
    if abs(d) < COIN_FLIP:
        head = "Close to a coin flip" if one_r else "Close to break-even"
    elif abs(d) < STRONG:
        head = "Leans toward the target" if d > 0 else "Leans toward the stop"
    else:
        head = "Strongly toward the target" if d > 0 else "Strongly toward the stop"
    odds_s = f"target first {100 * pt:.1f} % vs stop first {100 * ps:.1f} %"
    line = (f"{head}: {odds_s}." if one_r else
            f"{head}: at {round(r, 2):g}R the target has to come first in {100 * even:.0f} % of the replays that hit "
            f"one side; it did in {100 * share:.0f} % ({odds_s}).")
    notes = []
    if odds.get("p_neither", 0) > MANY_NEITHER:
        notes.append(f"{100 * odds['p_neither']:.1f} % of the replays hit neither within {horizon_label}; the price "
                     "at the horizon decides those.")
    avg = odds.get("avg_R")
    if abs(d) >= COIN_FLIP and avg and (avg > 0) != (d > 0):
        notes.append(f"Average R is {avg:+.3f} all the same: the replays that hit neither pull it the other way.")
    return line, notes


def direction_verdict(p_beat: float, benchmark: str, horizon_label: str) -> str:
    """One line on beating the benchmark, with the Time Machine's thresholds around 50 %."""
    d = p_beat - 0.5
    if abs(d) < COIN_FLIP:
        head = f"Close to a coin flip against {benchmark}"
    elif abs(d) < STRONG:
        head = f"Leans toward {'beating' if d > 0 else 'lagging'} {benchmark}"
    else:
        head = f"Strongly toward {'beating' if d > 0 else 'lagging'} {benchmark}"
    return f"{head}: ahead of it at {horizon_label} in {100 * p_beat:.1f} % of the replays."


def rating(p_beat: float | None, expected_excess: float | None, skill: dict[str, Any] | None) -> tuple[str, str]:
    """The 5-tier rating, by formula. gap = P(beat benchmark) - 0.5:
    under 5 points → Hold (no direction claimed); 5 to 15 → Overweight / Underweight; 15 or more → Buy / Sell.
    A directional call also needs the walk-forward record to show skill (a Brier score significantly below a coin
    flip's 0.25, one-sided p < 0.05, over at least MIN_SKILL_WINDOWS windows) and the expected excess return to agree
    in sign; otherwise REVIEW."""
    if p_beat is None:
        return REVIEW, "no simulated probability (not enough data)"
    d = p_beat - 0.5
    if abs(d) < COIN_FLIP:
        return "Hold", f"P(beat benchmark) {100 * p_beat:.1f} % is within 5 points of a coin flip"
    if expected_excess is not None and (expected_excess > 0) != (d > 0):
        return REVIEW, (f"P(beat benchmark) {100 * p_beat:.1f} % and the expected excess return "
                        f"{100 * expected_excess:+.2f} % point in different directions")
    if not skill or (skill.get("windows") or 0) < MIN_SKILL_WINDOWS:
        n = (skill or {}).get("windows") or 0
        return REVIEW, f"only {n} walk-forward windows; a directional call needs {MIN_SKILL_WINDOWS}"
    if not skill.get("skill_significant"):
        return REVIEW, (f"the model leans {'up' if d > 0 else 'down'} but its walk-forward Brier score "
                        f"{skill.get('brier')} is not significantly better than a coin flip's 0.25 "
                        f"(p = {skill.get('skill_p_value')})")
    proof = f"walk-forward Brier {skill['brier']} vs 0.25, p = {skill['skill_p_value']}"
    if d >= STRONG:
        return "Buy", f"P(beat benchmark) {100 * p_beat:.1f} %, 15+ points above a coin flip; {proof}"
    if d > 0:
        return "Overweight", f"P(beat benchmark) {100 * p_beat:.1f} %, 5-15 points above a coin flip; {proof}"
    if d <= -STRONG:
        return "Sell", f"P(beat benchmark) {100 * p_beat:.1f} %, 15+ points below a coin flip; {proof}"
    return "Underweight", f"P(beat benchmark) {100 * p_beat:.1f} %, 5-15 points below a coin flip; {proof}"


# ============================================================================ walk-forward (the Time Machine's history)
def walk_forward(asset_ret: np.ndarray, bench_ret: np.ndarray, horizon: int, *, windows: int = 24,
                 train_days: int = 756, replays: int = 2000, seed: int = 19, vol_window: int = 20,
                 alpha: float = 1.0, labels: list[str] | None = None,
                 state_ret: np.ndarray | None = None) -> dict[str, Any]:
    """Re-run the forecast on past, non-overlapping windows using only the data before each one, and score it against
    what happened: Brier score of P(beat benchmark) (0.25 = coin flip; lower is better), the directional hit rate of
    calls at least 5 points from 50 %, and how often the 5-95 % range held the realised return (should be ~90 %).
    `labels` (one date per return) names each window's start; `state_ret` is the series whose regimes key the pool
    (default: the asset's own returns; a fund uses its benchmark's)."""
    T = len(asset_ret)
    state_ret = asset_ret if state_ret is None else state_ret
    rows: list[dict[str, Any]] = []
    end = T - horizon
    while len(rows) < windows:
        start = max(end - train_days, 0)
        if end - start < MIN_HISTORY:
            break
        tr_a, tr_b = asset_ret[start:end], bench_ret[start:end]
        try:
            states, _ = regime_states(state_ret[start:end], vol_window)
        except FinMathError:
            break
        P = transition_matrix(transition_counts(states), alpha)
        draws = simulate_draws(states, P, int(states[-1]), horizon, replays, seed)
        a = np.cumprod(1.0 + tr_a[draws], axis=1)[:, -1] - 1.0
        b = np.cumprod(1.0 + tr_b[draws], axis=1)[:, -1] - 1.0
        p = float(np.mean(a > b))
        srt = np.sort(a)
        lo, hi = pct(srt, 0.05), pct(srt, 0.95)
        real_a = float(np.prod(1.0 + asset_ret[end:end + horizon]) - 1.0)
        real_b = float(np.prod(1.0 + bench_ret[end:end + horizon]) - 1.0)
        rows.append({
            "start": labels[end] if labels else end, "p_beat": r4(p), "p5": r4(lo), "p95": r4(hi),
            "realised_return": r4(real_a), "realised_excess": r4(real_a - real_b), "beat": real_a > real_b,
            "in_band": lo <= real_a <= hi,
        })
        end -= horizon
    rows.reverse()
    n = len(rows)
    if not n:
        return {"windows": 0, "rows": [], "note": "not enough history for a single walk-forward window"}
    p = np.array([r["p_beat"] for r in rows])
    y = np.array([1.0 if r["beat"] else 0.0 for r in rows])
    brier = float(np.mean((p - y) ** 2))
    called = np.abs(p - 0.5) >= COIN_FLIP
    hits = ((p > 0.5) == (y > 0.5)) & called
    # Is the Brier score really below a coin flip's, or is the gap noise? One-sided paired t-test on the per-window
    # improvement 0.25 - (p - y)^2.
    gain = 0.25 - (p - y) ** 2
    sd = float(np.std(gain, ddof=1)) if n > 1 else 0.0
    t = float(np.mean(gain)) / (sd / math.sqrt(n)) if sd > 0 else 0.0
    p_skill = t_sf(t, n - 1) if n > 1 and sd > 0 else 1.0
    return {
        "windows": n, "horizon_days": horizon, "train_days": train_days, "replays_per_window": replays,
        "brier": r4(brier), "brier_skill_vs_coin_flip": r4(1.0 - brier / 0.25),
        "skill_t": r4(t), "skill_p_value": r4(p_skill), "skill_significant": bool(n > 1 and p_skill < 0.05),
        "directional_calls": int(called.sum()),
        "directional_hit_rate": r4(float(hits.sum() / called.sum())) if called.any() else None,
        "band_coverage_90": r4(float(np.mean([r["in_band"] for r in rows]))),
        "mean_p_beat": r4(float(np.mean(p))), "realised_beat_rate": r4(float(np.mean(y))),
        "rows": rows,
    }


# ============================================================================ covariance and optimisers
def ledoit_wolf(returns: np.ndarray) -> tuple[np.ndarray, float]:
    """Ledoit-Wolf (2004) shrinkage of the sample covariance towards a scaled identity. Returns (daily covariance,
    shrinkage intensity in [0, 1]). Stable with few days per asset, unlike the raw sample covariance."""
    X = returns - returns.mean(axis=0)
    T, N = X.shape
    S = X.T @ X / T
    mu = float(np.trace(S)) / N
    F = mu * np.eye(N)
    d2 = float(np.sum((S - F) ** 2)) / N
    if d2 <= 0:
        return S, 0.0
    b2_bar = (float(np.sum(np.sum(X ** 2, axis=1) ** 2)) - T * float(np.sum(S ** 2))) / (T ** 2) / N
    delta = min(max(b2_bar, 0.0), d2) / d2
    return delta * F + (1.0 - delta) * S, float(delta)


def project_capped_simplex(v: np.ndarray, cap: float, total: float = 1.0) -> np.ndarray:
    """Euclidean projection onto {0 <= w <= cap, sum w = total} (bisection on the shift)."""
    n = len(v)
    if cap * n < total - EPS:
        raise FinMathError(f"a {100 * cap:.1f} % cap cannot hold {n} assets at 100 %: raise the cap or add assets")
    lo, hi = float(v.min()) - cap - 1.0, float(v.max()) + 1.0
    for _ in range(200):
        mid = (lo + hi) / 2.0
        if np.clip(v - mid, 0.0, cap).sum() > total:
            lo = mid
        else:
            hi = mid
    return np.clip(v - (lo + hi) / 2.0, 0.0, cap)


def cap_weights(w: np.ndarray, cap: float) -> np.ndarray:
    """size.py's allocate() on weights: pin anything over the cap at the cap and share the rest out by weight,
    again and again until nobody is over."""
    n = len(w)
    if cap * n < 1.0 - EPS:
        raise FinMathError(f"a {100 * cap:.1f} % cap cannot hold {n} assets at 100 %: raise the cap or add assets")
    w = np.asarray(w, dtype=float)
    out = np.zeros(n)
    active = list(range(n))
    left = 1.0
    while active:
        ws = w[active].sum()
        trial = {i: left * w[i] / ws if ws > 0 else left / len(active) for i in active}
        over = [i for i in active if trial[i] > cap + EPS]
        if not over:
            for i in active:
                out[i] = trial[i]
            break
        for i in over:
            out[i] = cap
            left -= cap
        active = [i for i in active if i not in over]
        if left <= EPS:
            break
    return out


def min_variance(S: np.ndarray, cap: float = 1.0, iters: int = 20000) -> np.ndarray:
    """Long-only minimum-variance weights under a per-asset cap: projected gradient descent on w'Sw."""
    n = S.shape[0]
    w = project_capped_simplex(np.full(n, 1.0 / n), cap)
    L = 2.0 * float(np.max(np.linalg.eigvalsh(S))) or 1.0
    for _ in range(iters):
        nw = project_capped_simplex(w - (2.0 * S @ w) / L, cap)
        if np.max(np.abs(nw - w)) < 1e-12:
            w = nw
            break
        w = nw
    return w


def risk_parity(S: np.ndarray, iters: int = 5000) -> np.ndarray:
    """Equal-risk-contribution weights (each asset adds the same share of portfolio variance), long-only."""
    w = 1.0 / np.sqrt(np.diag(S))
    w /= w.sum()
    for _ in range(iters):
        rc = w * (S @ w)
        nw = w * np.sqrt(rc.mean() / np.maximum(rc, 1e-300))
        nw /= nw.sum()
        if np.max(np.abs(nw - w)) < 1e-12:
            return nw
        w = nw
    return w


def risk_contributions(w: np.ndarray, S: np.ndarray) -> np.ndarray:
    var = float(w @ S @ w)
    return w * (S @ w) / var if var > 0 else np.zeros_like(w)


def optimise(returns: np.ndarray, method: str, cap: float) -> dict[str, Any]:
    """Weights for (days x assets) daily returns. Methods: equal, inverse_vol, min_variance, risk_parity.
    Covariance is Ledoit-Wolf shrunk; caps are applied with size.py's redistribution (min_variance has the cap
    inside the optimisation)."""
    n = returns.shape[1]
    S, delta = ledoit_wolf(returns)
    if method == "equal":
        w = cap_weights(np.full(n, 1.0 / n), cap)
    elif method == "inverse_vol":
        w = cap_weights(1.0 / np.sqrt(np.diag(S)), cap)
    elif method == "min_variance":
        w = min_variance(S, cap)
    elif method == "risk_parity":
        w = cap_weights(risk_parity(S), cap)
    else:
        raise FinMathError(f"unknown method {method!r}: use equal, inverse_vol, min_variance or risk_parity")
    w = np.where(w < 1e-6, 0.0, w)
    w = w / w.sum()
    vol = math.sqrt(float(w @ S @ w) * TRADING_DAYS)
    return {"weights": w, "volatility": vol, "risk_contributions": risk_contributions(w, S), "shrinkage": delta,
            "asset_volatility": np.sqrt(np.diag(S) * TRADING_DAYS)}


# ============================================================================ sizing, rebalancing and the risk committee
def whole_shares(dollars: dict[str, float], prices: dict[str, float], order: list[str], cap: float,
                 cash: float) -> dict[str, int]:
    """size.py: floor each slice, then buy one more share at a time for the stock furthest below its slice while
    cash lasts and the cap holds."""
    shares = {t: math.floor(dollars[t] / prices[t] + EPS) if dollars[t] > 0 else 0 for t in order}
    left = cash - sum(shares[t] * prices[t] for t in order)
    while True:
        best, gap = None, None
        for t in order:
            p = prices[t]
            if p > left + EPS or (shares[t] + 1) * p > cap + EPS:
                continue
            g = dollars[t] - shares[t] * p
            if best is None or g > gap + EPS:
                best, gap = t, g
        if best is None:
            break
        shares[best] += 1
        left -= prices[best]
    return shares


DEFAULT_LIMITS: dict[str, Any] = {
    "cash_buffer_pct": 2.0,  # of NAV, never invested
    "max_position_pct": 25.0,  # of NAV, per holding
    "min_trade_value": 0.0,  # base currency; smaller trades are dropped
    "max_turnover_pct": 50.0,  # of NAV traded in one rebalance (buys + sells)
    "max_var_pct": 15.0,  # simulated 95 % VaR of the fund over the horizon, % of NAV
    "max_beta": 1.5,  # historical beta of the proposed fund to its benchmark
    "blocked": [],  # symbols never bought
    "allow_short": False,
    "fractional": False,  # whole shares unless the broker takes fractions
}


def rebalance_plan(positions: dict[str, float], prices: dict[str, float], cash: float, target: dict[str, float],
                   limits: dict[str, Any]) -> dict[str, Any]:
    """Trades that move the book to `target` weights (base-currency prices). Investable = NAV minus the cash buffer;
    each target is capped at max_position_pct of NAV (redistributed by weight), sized in whole shares unless
    fractional, and trades under min_trade_value are dropped. Sells come first so they fund the buys."""
    nav = cash + sum(q * prices[s] for s, q in positions.items())
    if nav <= 0:
        raise FinMathError("the book has no value to rebalance")
    investable = nav * (1.0 - limits["cash_buffer_pct"] / 100.0)
    cap = nav * limits["max_position_pct"] / 100.0
    syms = [s for s in target if target[s] > 0]
    w = np.array([target[s] for s in syms])
    w = w / w.sum()
    cap_frac = min(1.0, cap / investable) if investable > 0 else 1.0
    if cap_frac * len(syms) < 1.0 - EPS:
        dollars = {s: cap for s in syms}  # not enough names to place everything under the cap: rest stays idle
    else:
        dollars = {s: float(x) * investable for s, x in zip(syms, cap_weights(w, cap_frac))}
    order = sorted(syms, key=lambda s: -dollars[s])
    if limits.get("fractional"):
        tq = {s: math.floor(dollars[s] / prices[s] * 1e4) / 1e4 for s in syms}
    else:
        tq = whole_shares(dollars, prices, order, cap, min(investable, sum(dollars.values())))
    trades = []
    for s in sorted(set(positions) | set(syms)):
        cur = positions.get(s, 0.0)
        new = tq.get(s, 0.0)
        dq = new - cur
        if abs(dq) < 1e-9:
            continue
        value = abs(dq) * prices[s]
        if value < limits.get("min_trade_value", 0.0):
            continue
        trades.append({"symbol": s, "side": "buy" if dq > 0 else "sell", "quantity": r4(abs(dq)),
                       "price": r4(prices[s]), "value": round(value, 2),
                       "from_quantity": r4(cur), "to_quantity": r4(new)})
    trades.sort(key=lambda t: (t["side"] != "sell", -t["value"]))
    after = dict(positions)
    for t in trades:
        after[t["symbol"]] = after.get(t["symbol"], 0.0) + (t["quantity"] if t["side"] == "buy" else -t["quantity"])
    invested = sum(q * prices[s] for s, q in after.items())
    return {"nav": round(nav, 2), "investable": round(investable, 2), "trades": trades,
            "positions_after": {s: r4(q) for s, q in after.items() if abs(q) > 1e-9},
            "cash_after": round(nav - invested, 2),
            "weights_after": {s: r4(q * prices[s] / nav) for s, q in after.items() if abs(q) > 1e-9},
            "idle_cash": round(nav - invested - nav * limits["cash_buffer_pct"] / 100.0, 2)}


def risk_committee(trades: list[dict[str, Any]], positions: dict[str, float], prices: dict[str, float], cash: float,
                   limits: dict[str, Any], fund_metrics: dict[str, Any] | None = None) -> dict[str, Any]:
    """PASS or BLOCK for every proposed trade, checked in order as if each PASS had filled (check.py), plus checks on
    the whole proposal: turnover, simulated VaR and beta. Reasons are spelled out; a sell that only reduces a holding
    is never blocked, so getting out is always possible."""
    nav = cash + sum(q * prices[s] for s, q in positions.items())
    held = dict(positions)
    free = cash
    blocked = {str(b).upper() for b in limits.get("blocked") or []}
    verdicts = []
    traded = 0.0
    for t in trades:
        s, q, v = t["symbol"], t["quantity"], t["value"]
        reasons: list[str] = []
        if t["side"] == "sell":
            if q > held.get(s, 0.0) + 1e-9 and not limits.get("allow_short"):
                reasons.append(f"short sale: selling {q:g} but holding {held.get(s, 0.0):g} (allow_short is off)")
        else:
            if s.upper() in blocked:
                reasons.append(f"{s} is on the blocked list")
            pos_after = (held.get(s, 0.0) + q) * prices[s]
            if pos_after > nav * limits["max_position_pct"] / 100.0 + 0.01:
                reasons.append(f"position would be {100 * pos_after / nav:.1f} % of NAV, over the "
                               f"{limits['max_position_pct']:g} % limit")
            floor = nav * limits["cash_buffer_pct"] / 100.0
            if free - v < floor - 0.01:
                reasons.append(f"needs {v:,.2f} but only {max(0.0, free - floor):,.2f} is free above the "
                               f"{limits['cash_buffer_pct']:g} % cash buffer")
        status = "BLOCK" if reasons else "PASS"
        if status == "PASS":
            held[s] = held.get(s, 0.0) + (q if t["side"] == "buy" else -q)
            free += v if t["side"] == "sell" else -v
            traded += v
        verdicts.append({**t, "status": status, "reasons": reasons})
    checks = []
    turnover = 100.0 * traded / nav if nav > 0 else 0.0
    checks.append({"check": "turnover", "value": round(turnover, 2), "limit": limits["max_turnover_pct"],
                   "status": "PASS" if turnover <= limits["max_turnover_pct"] + 1e-9 else "BLOCK"})
    fm = fund_metrics or {}
    if fm.get("var95") is not None:
        var_pct = 100.0 * fm["var95"]
        checks.append({"check": "simulated_var95", "value": round(var_pct, 2), "limit": limits["max_var_pct"],
                       "status": "PASS" if var_pct <= limits["max_var_pct"] + 1e-9 else "BLOCK"})
    if fm.get("beta") is not None:
        checks.append({"check": "beta", "value": fm["beta"], "limit": limits["max_beta"],
                       "status": "PASS" if fm["beta"] <= limits["max_beta"] + 1e-9 else "BLOCK"})
    ok = all(v["status"] == "PASS" for v in verdicts) and all(c["status"] == "PASS" for c in checks)
    return {"status": "PASS" if ok else "BLOCK", "trades": verdicts, "checks": checks,
            "passed": sum(v["status"] == "PASS" for v in verdicts),
            "blocked": sum(v["status"] == "BLOCK" for v in verdicts)}
