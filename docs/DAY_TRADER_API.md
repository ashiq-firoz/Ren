# Day Trader desk API (simulation)

A paper day-trading desk per workspace (`desk = "main"`). The wallet holds simulated money; every buy and sell fills at
the **live** NSE price (Yahoo Finance) with slippage and Groww's published intraday charges. Nothing touches a real
broker. The engine trades only after **Start** and runs each NSE trading day until **Stop**:

| IST | Phase | What the engine does |
|---|---|---|
| before 09:15 | `pre_open` | nothing (waits) |
| 09:15–09:30 | `opening_range` | builds the 15-minute opening range |
| 09:30 | `trading` | morning scan: universe → opening ranges, news tags, focus list, Time Machine per focus stock |
| 09:30–entry_end | `trading` | opening-range breakout triggers → Time Machine on the exact plan → size → risk check → simulated buy |
| any time in session | `trading` | manages open positions every ~30 s: stop, target, daily target, daily loss limit |
| flat_by (15:15) | `squared_off` | sells every intraday position at the live price |
| 15:30–report_at | `post_market` | news refresh |
| report_at (17:30) | `closed` | daily report (Markdown + charts) |
| weekend / no NSE bars | `weekend` / `holiday` | nothing |
| not started | `stopped` | nothing |

All routes need the usual auth headers. Money is INR. Times are ISO-8601 UTC unless named `*_ist` / `HH:MM` (IST).

## Routes

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/api/daytrader/desk` | | `DtDesk` |
| POST | `/api/daytrader/desk/fund` | `{ "amount": number }` | `DtDesk`. Sets the simulation wallet to `amount` (refused while positions are open) |
| PATCH | `/api/daytrader/desk/settings` | `Partial<DtSettings>` | `DtDesk` |
| POST | `/api/daytrader/desk/holdings` | `{ "holdings": [{ "symbol", "quantity", "average_price"? }] }` | `DtDesk`. Replaces the long-term holdings (protected) |
| POST | `/api/daytrader/desk/start` | | `DtDesk`. Refused when the wallet has no cash |
| POST | `/api/daytrader/desk/stop` | `{ "square_off": boolean }` (default true) | `DtDesk`. Stops new entries; squares off open positions at the live price |
| POST | `/api/daytrader/desk/scan` | | `DtDesk`. Runs the analysis now (can take ~1 min); works outside market hours on the latest session |
| POST | `/api/daytrader/desk/report` | | `{ "report": DtReport, "desk": DtDesk }` |
| GET | `/api/daytrader/chat` | | `{ "messages": DtChatMessage[] }` |
| POST | `/api/daytrader/chat` | `{ "message": string }` | `{ "messages": DtChatMessage[] }` (the reply arrives as `status: "pending"`, then `done`) |

Errors: HTTP 400 with `{ "detail": string }`.

Chart images are workspace PNG paths (e.g. `shared/daytrader/main/days/2026-11-05/tm-RELIANCE.NS.png`). Load them with
`GET /api/files/download?path=<path>` (bearer auth, so fetch as a blob, as `components/files/file-viewer.tsx` does).

## Types

```ts
type DtPhase = "stopped" | "pre_open" | "opening_range" | "trading" | "squared_off" | "post_market" | "closed"
  | "holiday" | "weekend";

interface DtSettings {
  target_profit_pct: number;   // daily target, % of the day's starting equity (default 10); reaching it books profits and stops for the day
  max_daily_loss_pct: number;  // stop for the day at this loss (default 2)
  risk_per_trade_pct: number;  // loss at the stop per trade, % of equity (default 0.5)
  max_position_pct: number;    // one position's value, % of equity (default 25)
  max_trades_per_day: number;  // default 6
  max_open_positions: number;  // default 3
  target_r: number;            // target = entry + R x risk (default 2)
  stop_rule: "or_mid" | "or_low" | "atr";
  or_minutes: number;          // opening range length in minutes (default 15)
  entry_start: string;         // "09:30"
  entry_end: string;           // "14:45"
  flat_by: string;             // "15:15"
  report_at: string;           // "17:30"
  protect_holdings: boolean;   // never sell holdings the desk did not buy today (default true)
  allow_short: boolean;        // default false
  universe: "NIFTY50" | "WATCHLIST";
  watchlist: string[];         // tickers like "RELIANCE.NS"; scanned in addition to the universe
  slippage_bps: number;        // adverse fill vs the live price (default 5)
  focus_size: number;          // stocks analysed each morning (default 10)
  min_avg_r: number;           // take a trade only when the Time Machine's average R is above this (default 0)
}

interface DtDesk {
  desk: string;
  exists: boolean;             // false until funded
  running: boolean;
  started_at: string | null;
  stopped_at: string | null;
  settings: DtSettings;
  wallet: {
    cash: number; equity: number; positions_value: number; holdings_value: number;
    start_capital: number; total_pnl: number; total_pnl_pct: number; currency: "INR";
  };
  today: {
    date: string; phase: DtPhase; status_line: string; trading_day: boolean | null;
    start_equity: number | null; realized_pnl: number; unrealized_pnl: number; charges: number;
    pnl: number; pnl_pct: number; target_pct: number; target_amount: number; target_progress: number;
    target_hit: boolean; loss_limit_hit: boolean; trades: number; wins: number; losses: number;
  };
  positions: DtPosition[];     // open simulated intraday positions
  holdings: DtHolding[];       // long-term holdings (protected when settings.protect_holdings)
  trades: DtTrade[];           // today's trades, newest first
  focus: DtFocus[];            // today's stocks to focus, best first
  focus_chart: string | null;  // PNG path: the focus scores
  activity: DtEvent[];         // today's engine log, newest first
  reports: DtReport[];         // newest first
  equity_curve: { time: string; equity: number }[];  // today, one point per engine tick with a change
  market: { now_ist: string; open: string; close: string; source: string };
  disclaimer: string;
}

interface DtPosition {
  symbol: string; name: string | null; side: "long" | "short"; quantity: number;
  entry_price: number; entry_time: string; stop: number; target: number;
  last_price: number | null; last_time: string | null; value: number | null;
  unrealized_pnl: number | null; unrealized_pct: number | null; trade_id: string;
}

interface DtHolding {
  symbol: string; quantity: number; average_price: number | null;
  last_price: number | null; value: number | null; protected: boolean;
}

interface DtTrade {
  id: string; symbol: string; side: "long" | "short"; quantity: number;
  entry_price: number; entry_time: string; stop: number; target: number;
  exit_price: number | null; exit_time: string | null;
  exit_reason: "target" | "stop" | "flat_by" | "daily_target" | "loss_limit" | "stopped" | "manual" | null;
  pnl: number | null; charges: number; r_multiple: number | null; status: "open" | "closed";
  tm_verdict: string | null;
}

interface DtFocus {
  symbol: string; name: string | null; rank: number; score: number; reasons: string[];
  last_price: number | null; change_pct: number | null; or_high: number | null; or_low: number | null;
  news: { count: number; tags: string[]; latest: { title: string; source: string | null; time: string | null; link: string | null } | null };
  status: "watching" | "triggered" | "traded" | "skipped" | "no_setup";
  skip_reason: string | null;
  tm: {
    entry: number; stop: number; target: number; p_target: number; p_stop: number; p_neither: number;
    avg_R: number; verdict: string; history: string | null; seed: number; replays: number;
  } | null;
  chart: string | null;        // PNG path: this stock's Time Machine fan chart
}

interface DtEvent { time: string; kind: "info" | "scan" | "signal" | "buy" | "sell" | "skip" | "risk" | "report" | "error"; text: string; symbol: string | null; }

interface DtReport { date: string; markdown: string; pnl: number; pnl_pct: number; trades: number; charts: string[]; }

interface DtChatMessage {
  id: string; role: "user" | "assistant"; content: string; created_at: string;
  status: "done" | "pending" | "failed"; task_id: string | null; step: string | null;
}
```
