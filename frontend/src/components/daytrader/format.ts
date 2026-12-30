import type { BadgeTone } from "@/components/ui/badge";
import type { DtExitReason, DtFocusStatus, DtPhase, DtToday } from "@/lib/types";

/* ---------------- Money & numbers (INR, Indian digit grouping) ---------------- */

const inrFormatters = new Map<number, Intl.NumberFormat>();
function inrFormatter(decimals: number) {
  let f = inrFormatters.get(decimals);
  if (!f) {
    f = new Intl.NumberFormat("en-IN", {
      style: "currency",
      currency: "INR",
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    });
    inrFormatters.set(decimals, f);
  }
  return f;
}

const isNum = (n: number | null | undefined): n is number => typeof n === "number" && Number.isFinite(n);

/** ₹1,00,000.00 */
export function inr(n: number | null | undefined, decimals = 2): string {
  return isNum(n) ? inrFormatter(decimals).format(n) : "—";
}

/** +₹1,234.50 / −₹980.00 */
export function signedInr(n: number | null | undefined, decimals = 2): string {
  if (!isNum(n)) return "—";
  const body = inrFormatter(decimals).format(Math.abs(n));
  return n > 0 ? `+${body}` : n < 0 ? `−${body}` : body;
}

const priceFormat = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

/** A share price without the symbol: 2,914.35 */
export function price(n: number | null | undefined): string {
  return isNum(n) ? priceFormat.format(n) : "—";
}

/** For values already in percent units (`*_pct` fields): +1.25% */
export function pct(n: number | null | undefined, opts: { digits?: number; signed?: boolean } = {}): string {
  if (!isNum(n)) return "—";
  const digits = opts.digits ?? 2;
  const body = `${Math.abs(n).toFixed(digits)}%`;
  if (n < 0) return `−${body}`;
  return opts.signed && n > 0 ? `+${body}` : body;
}

/** Probabilities may arrive as 0..1 or as percent; always render as a percent. */
export function prob(n: number | null | undefined): string {
  if (!isNum(n)) return "—";
  const v = n > 1 ? n : n * 100;
  return `${Math.round(v)}%`;
}

/** R multiple: +1.8R */
export function rMultiple(n: number | null | undefined, digits = 2): string {
  if (!isNum(n)) return "—";
  const body = `${Math.abs(n).toFixed(digits)}R`;
  return n > 0 ? `+${body}` : n < 0 ? `−${body}` : body;
}

export function qty(n: number | null | undefined): string {
  return isNum(n) ? new Intl.NumberFormat("en-IN").format(n) : "—";
}

/** Text colour for a profit / loss figure. */
export function pnlClass(n: number | null | undefined): string {
  if (!isNum(n) || n === 0) return "text-muted";
  return n > 0 ? "text-success" : "text-danger";
}

/* ---------------- Time (the desk runs on IST) ---------------- */

const IST = "Asia/Kolkata";
const istTimeFormat = new Intl.DateTimeFormat("en-IN", { timeZone: IST, hour: "2-digit", minute: "2-digit", hour12: false });
const istSecondsFormat = new Intl.DateTimeFormat("en-IN", {
  timeZone: IST,
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});
const istDateTimeFormat = new Intl.DateTimeFormat("en-IN", {
  timeZone: IST,
  day: "numeric",
  month: "short",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});
const istDayKeyFormat = new Intl.DateTimeFormat("en-CA", { timeZone: IST, year: "numeric", month: "2-digit", day: "2-digit" });

function parse(value: string | null | undefined): Date | null {
  if (!value) return null;
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? null : d;
}

/** "10:42" in IST (or the raw value when it is already a clock time). */
export function istTime(value: string | null | undefined, seconds = false): string {
  if (!value) return "—";
  if (/^\d{1,2}:\d{2}(:\d{2})?$/.test(value.trim())) return value.trim().slice(0, seconds ? 8 : 5);
  const d = parse(value);
  if (!d) return value;
  return (seconds ? istSecondsFormat : istTimeFormat).format(d);
}

/** "5 Nov, 09:12" in IST; the date is dropped when it is `today` (a YYYY-MM-DD IST date). */
export function istDateTime(value: string | null | undefined, today?: string | null): string {
  const d = parse(value);
  if (!d) return value || "—";
  if (today && istDayKeyFormat.format(d) === today) return istTimeFormat.format(d);
  return istDateTimeFormat.format(d);
}

/** "Wed, 5 Nov 2026" for a YYYY-MM-DD date. */
export function longDate(value: string): string {
  const d = parse(/^\d{4}-\d{2}-\d{2}$/.test(value) ? `${value}T12:00:00+05:30` : value);
  if (!d) return value;
  return d.toLocaleDateString("en-IN", { timeZone: IST, weekday: "short", day: "numeric", month: "short", year: "numeric" });
}

/* ---------------- Labels ---------------- */

export const PHASE_META: Record<DtPhase, { label: string; tone: BadgeTone }> = {
  stopped: { label: "Not started", tone: "neutral" },
  pre_open: { label: "Pre-open", tone: "info" },
  opening_range: { label: "Opening range", tone: "accent" },
  trading: { label: "Trading", tone: "success" },
  squared_off: { label: "Squared off", tone: "neutral" },
  post_market: { label: "Post-market", tone: "neutral" },
  closed: { label: "Closed", tone: "neutral" },
  holiday: { label: "NSE holiday", tone: "warning" },
  weekend: { label: "Weekend", tone: "neutral" },
};

export function phaseMeta(phase: string | null | undefined) {
  return (phase && PHASE_META[phase as DtPhase]) || { label: phase || "—", tone: "neutral" as BadgeTone };
}

export const EXIT_REASON: Record<DtExitReason, { label: string; tone: BadgeTone }> = {
  target: { label: "Target", tone: "success" },
  stop: { label: "Stop", tone: "danger" },
  flat_by: { label: "Flat-by", tone: "neutral" },
  daily_target: { label: "Daily target", tone: "success" },
  loss_limit: { label: "Loss limit", tone: "danger" },
  stopped: { label: "Desk stopped", tone: "neutral" },
  manual: { label: "Manual", tone: "neutral" },
};

export const FOCUS_STATUS: Record<DtFocusStatus, { label: string; tone: BadgeTone; color: string }> = {
  watching: { label: "Watching", tone: "info", color: "var(--info)" },
  triggered: { label: "Triggered", tone: "accent", color: "var(--accent)" },
  traded: { label: "Traded", tone: "success", color: "var(--success)" },
  skipped: { label: "Skipped", tone: "warning", color: "var(--warning)" },
  no_setup: { label: "No setup", tone: "neutral", color: "var(--border-strong)" },
};

export function focusStatusMeta(status: string) {
  return FOCUS_STATUS[status as DtFocusStatus] ?? { label: status, tone: "neutral" as BadgeTone, color: "var(--border-strong)" };
}

export const STOP_RULE_LABEL: Record<string, string> = {
  or_mid: "Opening-range midpoint",
  or_low: "Opening-range low",
  atr: "ATR-based",
};

/** "RELIANCE.NS" → "RELIANCE" (the exchange suffix is noise in tables). */
export function shortSymbol(symbol: string): string {
  return symbol.replace(/\.(NS|BO)$/i, "");
}

/** "reliance, TCS.NS infy" → ["RELIANCE.NS", "TCS.NS", "INFY.NS"] (bare NSE symbols get ".NS"). */
export function normalizeTickers(raw: string): string[] {
  const out: string[] = [];
  for (const part of raw.split(/[\s,;]+/)) {
    const t = part.trim().toUpperCase();
    if (!t) continue;
    const ticker = t.includes(".") || t.startsWith("^") ? t : `${t}.NS`;
    if (!out.includes(ticker)) out.push(ticker);
  }
  return out;
}

/**
 * Fraction (0..1, may overshoot) of the way to today's target. `target_progress` is read as a fraction or a percent —
 * whichever agrees with pnl / target_amount — so either backend convention renders correctly.
 */
export function targetFraction(today: DtToday): number {
  const v = today.target_progress;
  const expected = today.target_amount > 0 && isNum(today.pnl) ? today.pnl / today.target_amount : null;
  if (!isNum(v)) return expected ?? 0;
  if (expected === null) return Math.abs(v) > 1.5 ? v / 100 : v;
  return Math.abs(v - expected) <= Math.abs(v / 100 - expected) ? v : v / 100;
}
