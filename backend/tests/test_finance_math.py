"""Fund Manager math core (_fin_math): pure functions on synthetic series with known answers. No network."""
from __future__ import annotations

import itertools
import math

import numpy as np
import pytest

from app.tools.builtin import _fin_math as M


def _iid(n=756, seed=1):
    return np.random.default_rng(seed).normal(0.0004, 0.012, n)


def _vol_clustered(n=756, seed=1):
    """Returns whose volatility switches between 0.8 % and 2.5 % a day, staying put 98 % of the time."""
    rng = np.random.default_rng(seed)
    s, vol = 0, []
    for _ in range(n):
        if rng.random() > 0.98:
            s = 1 - s
        vol.append((0.008, 0.025)[s])
    return rng.normal(0.0004, 1.0, n) * np.array(vol)


def _ar1(n=756, phi=0.35, seed=1):
    rng = np.random.default_rng(seed)
    e = rng.normal(0, 0.012, n)
    r = np.zeros(n)
    for t in range(1, n):
        r[t] = phi * r[t - 1] + e[t]
    return r


# ============================================================================ statistics
def test_chi2_sf_matches_tables():
    assert M.chi2_sf(3.841459, 1) == pytest.approx(0.05, abs=1e-5)
    assert M.chi2_sf(18.307038, 10) == pytest.approx(0.05, abs=1e-5)
    assert M.chi2_sf(0.5, 4) == pytest.approx(math.exp(-0.25) * 1.25, abs=1e-9)  # closed form for df = 4
    assert M.chi2_sf(0.0, 3) == 1.0
    assert M.chi2_sf(200.0, 5) < 1e-30


def test_pct_is_the_time_machines_rule():
    a = np.arange(100.0)
    assert M.pct(a, 0.05) == 5.0 and M.pct(a, 0.5) == 50.0 and M.pct(a, 0.999) == 99.0


# ============================================================================ the Markov chain
def test_transition_matrix_recovers_a_known_chain():
    rng = np.random.default_rng(3)
    P_true = rng.dirichlet(np.ones(6) * 2, size=6)
    s = [0]
    for _ in range(40000):
        s.append(int(rng.choice(6, p=P_true[s[-1]])))
    P = M.transition_matrix(M.transition_counts(np.array(s)), alpha=1.0)
    assert np.allclose(P.sum(axis=1), 1.0)
    assert np.max(np.abs(P - P_true)) < 0.03
    pi = M.stationary(P)
    assert np.allclose(pi @ P, pi, atol=1e-10) and pi.sum() == pytest.approx(1.0)


def test_regime_states_are_known_at_the_close():
    r = _iid(300)
    states, cuts = M.regime_states(r, 20)
    assert (states[:19] == -1).all() and (states[19:] >= 0).all() and states.max() <= 5
    assert cuts[0] < cuts[1]
    # changing a later return never changes an earlier state (no look-ahead)
    r2 = r.copy()
    r2[200:] *= 3
    assert (M.regime_states(r2, 20, cuts)[0][:200] == M.regime_states(r, 20, cuts)[0][:200]).all()
    assert ((states[19:] % 2) == (r[19:] > 0)).all()


def test_student_t_tail():
    assert M.t_sf(1.713872, 23) == pytest.approx(0.05, abs=1e-5)
    assert M.t_sf(2.228139, 10) == pytest.approx(0.025, abs=1e-5)
    assert M.t_sf(0.0, 5) == pytest.approx(0.5)
    assert M.t_sf(-1.5, 8) == pytest.approx(1 - M.t_sf(1.5, 8))


@pytest.mark.parametrize("series,vol_sig,dir_sig", [
    (_iid(), False, False),
    (_iid(756, 2), False, False),
    (_vol_clustered(), True, False),
    (_ar1(), False, True),
])
def test_memory_tests_tell_noise_from_structure(series, vol_sig, dir_sig):
    """The trailing window makes the volatility level look persistent from one day to the next even for noise; the
    test must not be fooled, while real volatility clustering and real momentum must show, each in its own test."""
    fit = M.fit_chain(series)
    t = fit["tests"]
    assert t["volatility_memory"]["significant"] is vol_sig
    assert t["direction"]["significant"] is dir_sig
    assert t["volatility_memory"]["method"].startswith("permutation") and t["volatility_memory"]["lag_days"] == 20
    naive = M.independence_test(M.collapse(fit["counts"], lambda s: s // 2))
    assert naive["significant"]  # what a day-to-day chi-square would (wrongly, for noise) have reported


def test_fit_chain_needs_a_year():
    with pytest.raises(M.FinMathError):
        M.fit_chain(_iid(100))


def test_chain_report_is_plain_numbers():
    rep = M.chain_report(M.fit_chain(_vol_clustered(), shuffles=19))
    assert set(rep["transition_matrix"]) == set(M.STATE_NAMES)
    assert rep["volatility_level_now"] in M.VOL_LEVELS
    assert all(v > 1 for v in rep["volatility_level_expected_run_days"].values())
    for row in rep["transition_matrix"].values():
        assert sum(row.values()) == pytest.approx(1.0, abs=1e-3)
    assert rep["current_state"] in M.STATE_NAMES
    assert sum(rep["next_day_distribution"].values()) == pytest.approx(1.0, abs=1e-3)


# ============================================================================ the Time Machine
def test_draws_follow_the_chain_and_repeat_with_the_seed():
    r = _vol_clustered(800)
    fit = M.fit_chain(r, shuffles=9)
    states, P = fit["states"], fit["P"]
    d1 = M.simulate_draws(states, P, fit["current"], 30, 4000, 19)
    d2 = M.simulate_draws(states, P, fit["current"], 30, 4000, 19)
    d3 = M.simulate_draws(states, P, fit["current"], 30, 4000, 20)
    assert (d1 == d2).all() and not (d1 == d3).all()
    seq = states[d1]
    assert (seq >= 0).all()  # never a day without a state
    counts = M.transition_counts(np.concatenate([seq, -np.ones((len(seq), 1), int)], axis=1).ravel())
    emp = counts / counts.sum(axis=1, keepdims=True)
    assert np.max(np.abs(emp - P)) < 0.05  # simulated paths move between states as the chain says


def test_stop_is_checked_before_target():
    ohlc = np.array([[1.0, 1.10, 0.90, 1.0]])  # one day that touches both
    draws = np.zeros((50, 5), dtype=int)
    _, odds = M.replay_asset(draws, ohlc, 100.0, stop=95.0, target=105.0)
    assert odds["p_stop"] == 1.0 and odds["p_target"] == 0.0 and odds["avg_R"] == -1.0
    up = np.array([[1.0, 1.06, 0.99, 1.05]])
    _, odds = M.replay_asset(draws, up, 100.0, stop=95.0, target=110.0)
    assert odds["p_target"] == 1.0 and odds["r_at_target"] == 2.0
    with pytest.raises(M.FinMathError):
        M.replay_asset(draws, up, 100.0, stop=101.0, target=110.0)


def test_path_summary_and_portfolio_paths():
    ratios = np.array([[1.01, 1.00], [0.99, 1.02], [0.95, 0.98]])  # (A, B) close over previous close, per day
    draws = np.array([[0, 0], [1, 1], [2, 2]])
    v = M.replay_portfolio(draws, ratios, np.array([0.5, 0.3]), cash_weight=0.2)
    assert v[0, -1] == pytest.approx(0.2 + 0.5 * 1.01 ** 2 + 0.3)
    assert v[1, -1] == pytest.approx(0.2 + 0.5 * 0.99 ** 2 + 0.3 * 1.02 ** 2)
    assert v[2, -1] == pytest.approx(0.2 + 0.5 * 0.95 ** 2 + 0.3 * 0.98 ** 2)
    bench = M.replay_series(draws, np.array([1.0, 1.0, 1.0]))
    s = M.path_summary(v, bench)
    assert s["p_beat_benchmark"] == pytest.approx(2 / 3, abs=1e-4)  # the third path loses, the others gain
    assert s["horizon_days"] == 2 and len(s["bands"]) == 2 and len(s["bands"][0]) == len(M.BAND_Q)
    assert s["var95"] == pytest.approx(-(v[:, -1].min() - 1), abs=1e-4)


def test_verdicts_copy_the_time_machine():
    reel = {"p_target": 0.294, "p_stop": 0.255, "p_neither": 0.451, "r_at_target": 1.0, "avg_R": 0.034}
    line, notes = M.stop_target_verdict(reel, "21 trading days")
    assert line.startswith("Close to a coin flip: target first 29.4 % vs stop first 25.5 %")
    assert notes and "hit neither" in notes[0]
    two_r = {"p_target": 0.241, "p_stop": 0.505, "p_neither": 0.254, "r_at_target": 2.0, "avg_R": -0.1}
    assert M.stop_target_verdict(two_r, "x")[0].startswith("Close to break-even")
    assert M.direction_verdict(0.52, "SPY", "21 trading days").startswith("Close to a coin flip against SPY")
    assert M.direction_verdict(0.60, "^NSEI", "x").startswith("Leans toward beating ^NSEI")
    assert M.direction_verdict(0.30, "SPY", "x").startswith("Strongly toward lagging SPY")


def test_rating_is_a_formula_with_a_skill_gate():
    skilled = {"windows": 24, "brier": 0.21, "skill_p_value": 0.01, "skill_significant": True}
    assert M.rating(0.53, 0.002, skilled)[0] == "Hold"
    assert M.rating(0.53, 0.002, None)[0] == "Hold"  # Hold claims no direction, so needs no skill
    assert M.rating(0.70, 0.03, skilled)[0] == "Buy"
    assert M.rating(0.58, 0.01, skilled)[0] == "Overweight"
    assert M.rating(0.40, -0.01, skilled)[0] == "Underweight"
    assert M.rating(0.20, -0.04, skilled)[0] == "Sell"
    lucky = {"windows": 24, "brier": 0.245, "skill_p_value": 0.4, "skill_significant": False}
    assert M.rating(0.70, 0.03, lucky)[0] == M.REVIEW  # below 0.25, but by noise
    assert M.rating(0.70, 0.03, {**skilled, "windows": 5})[0] == M.REVIEW
    assert M.rating(0.70, -0.01, skilled)[0] == M.REVIEW  # probability and mean disagree
    assert M.rating(None, None, skilled)[0] == M.REVIEW


def test_walk_forward_scores_noise_as_no_skill():
    r, b = _iid(1400, 5), _iid(1400, 6)
    wf = M.walk_forward(r, b, 21, windows=20, train_days=756, replays=400, seed=19)
    assert wf["windows"] == 20 and len(wf["rows"]) == 20
    assert 0.15 < wf["brier"] < 0.35  # around a coin flip's 0.25
    assert not wf["skill_significant"] and wf["skill_p_value"] > 0.05
    assert 0.6 <= wf["band_coverage_90"] <= 1.0
    starts = [row["start"] for row in wf["rows"]]
    assert starts == sorted(starts)  # oldest first, non-overlapping
    assert all(b2 - a2 == 21 for a2, b2 in itertools.pairwise(starts))


# ============================================================================ risk statistics and indicators
def test_risk_stats_on_a_known_series():
    c = np.array([100.0, 110.0, 99.0, 120.0])
    st = M.risk_stats(c, c * 2)
    assert st["total_return"] == pytest.approx(0.2)
    assert st["max_drawdown"] == pytest.approx(-0.1)
    assert (st["drawdown_peak_index"], st["drawdown_trough_index"], st["drawdown_recovery_index"]) == (1, 2, 3)
    assert st["beta"] == pytest.approx(1.0) and st["correlation"] == pytest.approx(1.0)
    assert st["excess_total_return"] == pytest.approx(0.0)


def test_indicators():
    c = np.linspace(100, 200, 260)
    ind = M.indicators(c, c * 1.01, c * 0.99, c)
    assert ind["rsi_14"] == pytest.approx(100.0)
    assert ind["close_50_sma"] == pytest.approx(np.mean(c[-50:]), rel=1e-6)
    assert ind["close_200_sma"] == pytest.approx(np.mean(c[-200:]), rel=1e-6)
    assert ind["boll_upper"] > ind["boll_mid"] > ind["boll_lower"]
    short = M.indicators(c[:30], c[:30], c[:30], c[:30])
    assert short["close_200_sma"] is None and short["macd_signal"] is None


# ============================================================================ optimisers and sizing
def test_optimisers_on_uncorrelated_assets():
    S = np.diag([1.0, 4.0])
    assert M.min_variance(S) == pytest.approx([0.8, 0.2], abs=1e-6)
    assert M.min_variance(S, cap=0.6) == pytest.approx([0.6, 0.4], abs=1e-6)
    w = M.risk_parity(S)
    assert w == pytest.approx([2 / 3, 1 / 3], abs=1e-6)
    assert M.risk_contributions(w, S) == pytest.approx([0.5, 0.5], abs=1e-6)


def test_ledoit_wolf_and_optimise():
    rng = np.random.default_rng(2)
    X = rng.normal(0, [0.01, 0.02, 0.015], size=(600, 3))
    S, delta = M.ledoit_wolf(X)
    assert 0.0 <= delta <= 1.0 and np.all(np.linalg.eigvalsh(S) > 0)
    for method in ("equal", "inverse_vol", "min_variance", "risk_parity"):
        res = M.optimise(X, method, 0.5)
        assert res["weights"].sum() == pytest.approx(1.0) and res["weights"].max() <= 0.5 + 1e-9
    with pytest.raises(M.FinMathError):
        M.optimise(X, "min_variance", 0.2)  # 3 x 20 % cannot hold 100 %
    with pytest.raises(M.FinMathError):
        M.optimise(X, "max_sharpe", 0.5)


def test_cap_redistribution_and_projection():
    assert M.cap_weights(np.array([50.0, 30.0, 20.0]), 0.4) == pytest.approx([0.4, 0.36, 0.24])
    p = M.project_capped_simplex(np.array([0.9, 0.05, 0.05, -0.2]), 0.4)
    assert p.sum() == pytest.approx(1.0) and p.max() <= 0.4 + 1e-12 and p.min() >= 0


def test_whole_shares_spend_the_cash_without_breaking_the_cap():
    shares = M.whole_shares({"A": 600.0, "B": 400.0}, {"A": 70.0, "B": 45.0}, ["A", "B"], cap=650.0, cash=1000.0)
    assert shares["A"] * 70 <= 650 and shares["A"] * 70 + shares["B"] * 45 <= 1000
    assert 1000 - (shares["A"] * 70 + shares["B"] * 45) < 45  # nothing affordable is left idle


def test_rebalance_plan_and_risk_committee():
    lim = dict(M.DEFAULT_LIMITS)
    positions = {"A": 100.0}
    prices = {"A": 50.0, "B": 20.0}
    plan = M.rebalance_plan(positions, prices, 5000.0, {"A": 0.5, "B": 0.5}, lim)
    assert plan["nav"] == 10000.0
    assert plan["trades"][0]["side"] == "sell" or all(t["side"] == "buy" for t in plan["trades"])
    for w in plan["weights_after"].values():
        assert w <= lim["max_position_pct"] / 100 + 1e-9
    ok = M.risk_committee(plan["trades"], positions, prices, 5000.0, lim, {"var95": 0.05, "beta": 0.9})
    assert ok["status"] == "PASS", ok
    risky = M.risk_committee(plan["trades"], positions, prices, 5000.0, lim, {"var95": 0.30, "beta": 0.9})
    assert risky["status"] == "BLOCK" and any(c["check"] == "simulated_var95" and c["status"] == "BLOCK"
                                              for c in risky["checks"])
    blocked = M.risk_committee([{"symbol": "B", "side": "buy", "quantity": 10, "price": 20.0, "value": 200.0}],
                               positions, prices, 5000.0, {**lim, "blocked": ["B"]})
    assert blocked["trades"][0]["status"] == "BLOCK" and "blocked" in blocked["trades"][0]["reasons"][0]
    short = M.risk_committee([{"symbol": "A", "side": "sell", "quantity": 150, "price": 50.0, "value": 7500.0}],
                             positions, prices, 5000.0, lim)
    assert short["trades"][0]["status"] == "BLOCK" and "short" in short["trades"][0]["reasons"][0]
    exit_ok = M.risk_committee([{"symbol": "A", "side": "sell", "quantity": 100, "price": 50.0, "value": 5000.0}],
                               positions, prices, 5000.0, {**lim, "blocked": ["A"]})
    assert exit_ok["trades"][0]["status"] == "PASS"  # getting out is always possible
