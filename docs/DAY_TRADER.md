# Day Trader (simulation)

The **Day Trader** section (sidebar → Work → Day Trader) is a paper intraday desk on **live NSE prices**:

- **Wallet:** you put a simulation amount in the desk's wallet. Every buy and sell fills at the live price, with
  slippage and Groww's published intraday charges.
- **Engine:** a rules engine trades only after you press **Start**, every NSE session until you press **Stop**.
- **Chat:** a Day Trader agent has its own chat on the page (separate from Ren), where it explains, analyses and
  steers the desk.
- **No broker:** nothing reaches a real broker.

API contract for the page: [DAY_TRADER_API.md](DAY_TRADER_API.md).

## A trading day (IST)

| Time | What the engine does |
|---|---|
| 09:15 | Records the day's starting equity (the base for the profit target and the loss limit) |
| 09:15–09:30 | Each stock's opening range forms (`or_minutes`, default 15) |
| 09:30 | **Morning scan** (details below) |
| 09:30–14:45 | **Entries** on a focus stock's breakout (details below) |
| all session | **Position management** (details below) |
| 15:15 | Squares off every position the desk opened today |
| 17:30 | Writes the **daily report**: result against the target, trades, the focus list with every Time Machine chart, the headlines behind it |

**Morning scan:**

- Covers the NIFTY 50 (NSE's published list) plus your watchlist.
- Ranks a 0–100 focus score with the reasons in numbers: breakout, volume against the usual, the day's move, tagged
  headlines, and range width.
- For each stock to focus on, runs the **Time Machine** on its breakout plan and the **history** of that rule over
  ~59 past sessions, each with a chart.

**Entries:**

- A focus stock's first 5-minute close beyond its opening range triggers a fresh Time Machine on the exact plan at
  the live price.
- It is a trade only if the Time Machine's average R is above `min_avg_r` and it doesn't lean toward the stop.
- The position is then sized: the smallest of risk per trade ÷ risk per share, the position cap and the cash.
- Then every limit is checked, and the desk buys at the live price plus slippage.
- A breakout older than 10 minutes is not chased.

**Position management:**

- Stop and target are checked bar by bar since the entry (stop first) and on the live quote; a gap through the stop
  fills at the bar's open.
- **Daily target** (default 10 %): profits are booked, and no new entries are made that day.
- **Daily loss limit** (default 2 %): everything is closed.

Weekends are idle. A holiday is detected from the data: no NIFTY bars by 09:30. Started after the entry window (e.g.
in the evening), the desk waits for the next session.

**Protect holdings** (default on): list your long-term holdings on the page, and the desk never sells them. It only
trades positions it opened that day, and refuses shorts in held stocks.

## Where it comes from

Copied and adapted from your `skills/day-trader-skill`; nothing imports from `skills/`.

| Skill | What the desk uses |
|---|---|
| trader-scanner, trader-entry | The opening-range breakout and its trigger |
| trader-exit | Stop rules (range midpoint, range low, ATR), the R target, and refusing stops inside 0.05 % |
| trader-timemachine | Replays from the stock's own 5-minute bars at the same time of day, stop checked before target, and the history replay |
| trader-budget | Sizing |
| trader-risk | PASS/BLOCK with reasons |
| trader-news | Keyword tags, re-worded for Indian markets: results, order win, deal, block deal, analyst, promoter, SEBI… |

**Changed for NSE:**

- The 75-bar session (09:15–15:30).
- Vectorised replays: the same seed gives the same numbers.
- Google News India for headlines (Yahoo has none for Indian stocks).
- Yahoo's NSE 5-minute series usually lacks 1–3 bars a day, so a past session joins the replay pool when it has at
  least 70 of 75 bars, with gaps filled flat (no trade).

## What to expect

On 5 Nov 2026 the live scan picked BAJFINANCE, ICICIBANK, MARUTI and others (results-season movers with 2–4× volume).
For almost every one, the Time Machine said **"toward the stop"** for a 2R breakout target. The real history agreed:
ICICIBANK's breakout fired on 38 of 59 sessions, with 9 targets and 21 stops.

So with the defaults, the desk will often decline to trade. That is the rules working. A 10 % day is far beyond what
these odds support; the target works as a stop-for-the-day, not a forecast. Settings you can change on the page:

- target R, stop rule, minimum average R
- risk per trade, position cap, entry window
- universe and watchlist
- short selling

## Files

```
backend/app/services/daytrader.py        the engine: tick loop, scan, entries, exits, limits, Start/Stop, report, view
backend/app/tools/builtin/_dt_data.py    NSE 5-minute bars, live quotes, NIFTY 50 list, tagged news, trading days
backend/app/tools/builtin/_dt_math.py    opening range, plans, intraday Time Machine, history, sizing, charges, checks
backend/app/tools/builtin/_dt_desk.py    the paper desk: shared/daytrader/<desk>/ (desk, trades, results, chat, days/)
backend/app/tools/builtin/_dt_charts.py  Time Machine fan, focus scores, equity curve
backend/app/tools/builtin/daytrade.py    the agent's dt_* tools
backend/app/api/daytrader.py             /api/daytrader/* for the page, including the desk chat
frontend/src/app/(app)/daytrader/        the page; components in frontend/src/components/daytrader/
backend/tests/test_daytrader.py          math, a full simulated session, Start/Stop, holdings, API and chat
```

The engine loop runs inside the backend process (set `REN_DAYTRADER=0` to disable it). The backend must be running
during market hours for the desk to trade.

## Before real money (Groww)

Not built: this is the simulation step. Live trading through Groww's Trade API (`growwapi`) needs:

- a paid **Trading API subscription**
- an **API key** with a TOTP or secret login (daily approval)
- a **static IP** registered with Groww, because SEBI's retail algo framework (mandatory since 1 April 2026) only
  accepts API orders from a whitelisted IP; a home connection or laptop usually isn't one
- your explicit decision on per-order approval versus autonomous execution

The Groww SDK already has the calls the desk would map to: `place_order` (MIS), `get_positions_for_user`,
`get_holdings_for_user`, and `get_available_margin_details` (`mis_balance_available`).
