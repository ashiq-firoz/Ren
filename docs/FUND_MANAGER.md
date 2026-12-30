# Fund Manager

A Ren specialist (`fund-manager`) that runs a **paper** fund of US and Indian stocks, ETFs and indices from **facts
and math only**. Every figure it states comes from a deterministic tool: market data, filed statements, or math in
`backend/app/tools/builtin/_fin_math.py`. No model writes a number, a probability or a rating. It never places an
order: trades are proposals checked by a rules-based risk committee.

Ask Ren things like:

- "Set up an INR fund: ₹2.5L cash, 120 RELIANCE.NS at 1250, 40 TCS.NS, 80 INFY.NS"
- "Run the fund review" (or schedule it: "every Monday 8 am, review the main fund")
- "Time Machine on NVDA for a month with an 8 % stop and a 12 % target"
- "Is NIFTY's volatility regime persistent?" · "Risk-parity weights for AAPL, MSFT, INFY.NS, ITC.NS"
- "How have our past calls done?"

## Markets and symbols

| Market | How to write it | Benchmark | Currency |
|---|---|---|---|
| United States | `AAPL`, `BRK.B`, `NASDAQ:MSFT`, `SPY` | SPY | USD |
| India, NSE | `RELIANCE.NS` or `NSE:RELIANCE` | NIFTY 50 (`^NSEI`, alias `NIFTY`) | INR |
| India, BSE | `RELIANCE.BO` or `BSE:RELIANCE` (by name, not scrip code) | SENSEX (`^BSESN`, alias `SENSEX`) | INR |
| Indian ETFs | NSE symbol + `.NS`, e.g. `GOLDIETF.NS` (ICICI Prudential Gold ETF), `NIFTYBEES.NS` | NIFTY 50, or the underlying (e.g. `GC=F` for gold, in rupees) | INR |
| Reference series | `INR=X` (alias `USDINR`), `GC=F` gold, `SI=F` silver, `CL=F` WTI, `BZ=F` Brent | by quote currency | as quoted |

**Names, not tickers.** People ask about "icic gold etf" or "tata motors", not `GOLDIETF.NS`. `finance_search` resolves
names, and the agent is told to call it first and never to guess tickers.

- **Indian listings** come from NSE's own published lists of every ETF and equity, fetched with an honest User-Agent
  and cached for a day. Yahoo's search returns US funds for "icici gold etf", and Yahoo labels NSE ETFs `EQUITY`.
- **Matching** splits CamelCase security names (`ICICIPrudGoldETF` → icici prud gold etf), tolerates typos ("icic"),
  and weights rare words above common ones.
- **Ranking** puts an exact ticker first ("nifty bees" → `NIFTYBEES`), then the closest name ("tata motors" → Tata
  Motors Limited before Tata Motors Passenger Vehicles), and NSE's list before Yahoo.
- **Ambiguous queries** such as "icici etf" (38 matches) return candidates, and the agent asks which one is meant.

Reference series can be priced, measured and run through the Time Machine, but a fund can't hold them (nor
indices). An ETF has no company statements, so `finance_fundamentals` returns its NSE listing (issuer, underlying,
asset class, listing date, ISIN), and it never triggers a results-announcement flag.

Other exchanges are refused rather than guessed at. A fund has one base currency (USD or INR). Mixed holdings are
converted at each day's USD/INR close and kept to the days every market traded, so a holiday in one market folds into
the next common close and no return is lost. Yahoo's daily history for BSE single stocks is often short (some
start in 2026); when that happens the tool says so and points to the NSE listing.

## Tools (`finance` group)

| Tool | What it does | Risk |
|---|---|---|
| `finance_fund_review` | The whole pipeline in one call (below) plus a Markdown + Word report and a fan chart | medium (writes files) |
| `finance_book_get` / `finance_book_set` | The fund's book in `shared/fund/<fund>/book.json`: cash, holdings, benchmark, limits, horizon. The valuation returns NAV, cash, invested value and unrealised gain over the positions that have a recorded cost, and names the ones that don't, so the agent quotes these figures instead of computing them. A missing cost stays missing; it is never filled with today's price | low / medium |
| `finance_search` | Tickers from names: Indian ETFs and equities from NSE's lists (with issuer, underlying, listing date), US listings, FX and futures from Yahoo; typo-tolerant, ranked, flags confident matches | low |
| `finance_prices` | Verified snapshot: what it is (equity / ETF with underlying / index / FX / future), last and previous close, 1-day change, returns 1d–1y and YTD, 52-week range, SMA/EMA/RSI/MACD/Bollinger/ATR. A bad ticker is listed under `errors` without failing the rest | low |
| `finance_fundamentals` | Quarterly revenue, margins, EPS, YoY growth and TTM, as known on `as_of`; for an NSE ETF, its listing record instead | low |
| `finance_risk` | CAGR, volatility, Sharpe, Sortino, max drawdown (with dates), VaR/CVaR, beta, alpha, tracking error, correlations | low |
| `finance_markov` | The regime chain: transition matrix, long-run shares, run lengths, today's state, memory tests | low |
| `finance_time_machine` | Monte Carlo replays for one ticker, a set of weights, or a fund; stop/target odds; walk-forward record; rating | low (medium with a chart) |
| `finance_optimize` | Long-only weights: risk parity, minimum variance, inverse volatility or equal, capped | low |
| `finance_rebalance` | Target weights → whole-share paper trades → current vs proposed simulation → risk committee | low (medium if saved) |
| `finance_decisions` | Settles past calls whose holding window has traded and reports the track record | medium (writes the ledger) |

The agent is also granted `analytics`, `artifacts`, `documents`, `filesystem`, `memory` and `schedule`, and
deliberately **not** web search: no headlines, opinions or sentiment.

## The review pipeline

`finance_fund_review` always runs in this order:

1. **Settle** past calls whose holding window has fully traded.
2. **Facts**: prices for every holding and candidate, in the base currency, up to `as_of`.
3. **Markov chain** on the benchmark's returns: today's market regime.
4. **Time Machine** for every holding and for the fund, each with a walk-forward record.
5. **Ratings** by formula.
6. **Optimiser** target weights → whole-share paper trades under the fund's limits.
7. **Risk committee**: PASS / BLOCK per trade and on the whole proposal.
8. **Ledger**: every rating recorded with its probabilities (once per symbol, date and horizon).
9. **Report** in `shared/fund/<fund>/reports/`.

## The math

**Regime Markov chain.** Each trading day gets one of six states from data known at that day's close: volatility
level (calm / normal / stressed, terciles of the trailing 20-day realised volatility) × direction (up / down day).
Transition probabilities come from counted transitions with add-one smoothing. The tool also reports the long-run
state shares (the eigenvector of P' for eigenvalue 1) and the expected run lengths, 1 / (1 − P_ii).

**Memory tests**, so the chain's structure is shown, not assumed:

- *Volatility spells* compares the level on day *t* with the level 20 days later, whose windows share no returns,
  using a G² statistic with a **permutation** p-value (199 shuffles). A plain chi-square on day-to-day levels would
  call even random noise "significant", because neighbouring 20-day windows overlap; the unit tests check this.
- *Direction* asks whether today's up/down predicts tomorrow's, with an exact chi-square test (no overlap involved).

**Time Machine.** Adapted from day-trader-skill's Time Machine; that one replays 5-minute bars of the rest of a
session.

- **The pool:** every past day stored as (open, high, low, close) ÷ the previous close.
- **One replay:** start from today's state, step the chain, and draw a *real* past day whose state is the new state;
  scale it onto the running price. In each bar the stop is checked before the target, so a day that touches both
  counts as the stop.
- **A fund:** the chain runs on the benchmark, and every holding takes its own return from the same drawn day, so
  holdings move together as they really did and nothing about correlation is estimated.
- **Outputs:** P(up), P(beat benchmark), the median and the 5–95 % range, VaR / CVaR, drawdown odds, and
  stop/target odds with the Time Machine's verdict thresholds. A target worth R times the risk breaks even at a
  share of 1 / (1 + R); within 5 points of break-even is "coin flip", 5–15 points "leans", 15 or more "strongly".
- **Seed:** 19 by default. The same data and seed give the same numbers, and the agent always states the seed.

**Walk-forward record.** The forecast is re-run on up to 24 past, non-overlapping windows using only data from
before each one, then scored against what happened:

- the Brier score of P(beat benchmark), where a coin flip scores 0.25
- a one-sided paired t-test of whether it really beats 0.25 (Student-t via the incomplete beta function, no scipy)
- the directional hit rate
- 5–95 % band coverage, which should be about 90 %

**Rating.** A formula on gap = P(beat benchmark) − 0.5:

| Gap | Rating |
|---|---|
| Under 5 points | **Hold** (claims no direction) |
| 5 to 15 points | **Overweight / Underweight** |
| 15 points or more | **Buy / Sell** |

A directional rating also needs a walk-forward Brier score *significantly* better than a coin flip (p < 0.05 over at
least 12 windows), and the expected excess return must agree in sign. Otherwise the rating is **REVIEW**: the model
leans, but has not earned the right to a call. Expect many Holds and REVIEWs: daily stock direction is close to
unpredictable, and the record says so rather than hiding it.

**Construction and risk.**

- **Covariance:** Ledoit-Wolf shrinkage of the sample covariance.
- **Optimisers:** risk parity (equal risk contributions), minimum variance (projected gradient onto the capped
  simplex), inverse volatility, or equal weight.
- **Caps and sizing:** weights above the cap are pinned and the excess shared out by weight (day-trader-skill's
  `allocate`); positions are rounded to whole shares.
- **When the cap binds:** if the position cap can't hold the whole book (3 holdings × 25 % = 75 % of NAV), the result
  shows the method's own weights and a note saying how much stays idle. It doesn't let the cap quietly flatten the
  weights into equal slices.
- **Risk committee:** checks each trade in order, as if the previous ones had filled:
  - blocked tickers
  - maximum position %
  - cash buffer
  - short sales
  - turnover, simulated 95 % VaR and beta, checked on the whole proposal

  A sell that only reduces a holding is never blocked.

**Settlement.** A call enters at the first close after its date and is held for its horizon. It is settled only once
that whole window has traded, against the benchmark on the same days. Each settled call records:

- alpha against the benchmark
- whether its direction was right
- its Brier contribution
- whether the outcome fell inside the predicted band

## Data and point-in-time

| Data | Source | Point-in-time rule |
|---|---|---|
| Daily prices | Yahoo Finance chart API, split- and dividend-adjusted, explicit 10-year window; cached 6 h in `data/cache/finance` | Nothing after `as_of`; today's bar is dropped while its session is still trading |
| US statements | SEC EDGAR XBRL company facts; needs `SEC_USER_AGENT` ("Name email") or the **SEC EDGAR** connector | Only figures **filed** by `as_of`, restatements at the vintage current then; a missing Q4 is derived from the 10-K |
| Instrument directory | NSE's ETF list (`eq_etfseclist.csv`) and equity list (`EQUITY_L.csv`), cached a day; Yahoo's search for the rest | Listing facts only (issuer, underlying, listing date, ISIN) |
| Indian statements (and US without a User-Agent) | Yahoo fundamentals time series, dated by period end | A historical run sees a quarter only after its legal deadline: SEBI LODR Reg. 33, 45 days (60 for March); US 90 days |
| Results calendar | India: SEBI deadlines vs the quarters in the data. US: last earnings 8-K + 91 days ± 14 | Flags quarters not yet in the data; says "unknown" when the statements data is stale |

Every tool takes `as_of`; a date after today is clamped to today.

## Files

```
backend/app/tools/builtin/finance.py     the tool group, review pipeline, report and fan chart
backend/app/tools/builtin/_fin_math.py   pure math: indicators, risk stats, chain, tests, Time Machine, optimisers
backend/app/tools/builtin/_fin_data.py   markets/symbols, Yahoo + SEC clients, cache, FX, point-in-time rules
backend/app/tools/builtin/_fin_book.py   book + decision ledger (shared/fund/<fund>/), settlement, track record
backend/app/agents/defaults.py           FUND_MANAGER (business and personal modes)
backend/app/services/seed.py             sync_default_agents: adds it once to workspaces created before it existed
backend/tests/test_finance_math.py       known-answer tests for the math
backend/tests/test_finance_tools.py      the tools on mocked Yahoo/SEC markets (US + India), seeding and grants
```

## Provenance

Code was **copied and adapted** from the two projects in `skills/`. Nothing imports from `skills/`, and each adapted
module names its sources in its header.

**day-trader-skill** (MIT License, © 2026 Jake Schincariol):

- the Time Machine engine, percentile rule, verdict thresholds and notes
- the Yahoo chart client and the rule that only finished bars count
- cap-redistributing allocation and whole-share rounding
- per-order PASS/BLOCK checks
- the SEC XBRL quarterly builder

**TradingAgents** (Apache License 2.0, © Tauric Research):

- point-in-time clamps and statements as filed
- benchmark by exchange
- the 5-tier rating with REVIEW
- the book model that keeps "no book" and "flat" distinct
- the idempotent decision log
- settlement from the first close after a call, and scoring by rating

Its LLM analysts, bull/bear and risk debates, sentiment feeds and LangGraph runtime were deliberately **not** used.

**New here:**

- the regime Markov chain and its permutation and chi-square tests
- the Markov-keyed replay pool and joint fund replays
- walk-forward Brier / t-test skill gating
- Ledoit-Wolf shrinkage and the long-only optimisers
- FX conversion and the India market and SEBI deadline rules

## Limits

- Simulations replay the past; they are not predictions. Earnings, news, policy changes and halts can do what the
  sampled days never did.
- Yahoo's endpoints are free and unofficial: they can lag, change or rate-limit. Statements data can lag a release
  by days.
- The fund simulation is buy-and-hold over the horizon; the historical statistics behind it use constant weights.
- Not investment advice. Paper only; going live would be a separate, deliberate step outside this agent.
