"use client";

import { ChevronDown, RotateCcw, Save, SlidersHorizontal } from "lucide-react";
import { useId, useState, type ReactNode } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { SegmentedControl, Switch } from "@/components/ui/controls";
import { Field, Input, Select } from "@/components/ui/input";
import { useLocalPreference } from "@/hooks/use-browser";
import { toast } from "@/lib/toast";
import type { DtDesk, DtSettings, DtStopRule, DtUniverse } from "@/lib/types";
import { cn } from "@/lib/utils";
import { normalizeTickers, STOP_RULE_LABEL } from "./format";
import { FundWalletInline } from "./fund-wallet";
import { useUpdateDeskSettings } from "./use-daytrader";

type NumKey =
  | "target_profit_pct"
  | "max_daily_loss_pct"
  | "risk_per_trade_pct"
  | "max_position_pct"
  | "max_trades_per_day"
  | "max_open_positions"
  | "target_r"
  | "or_minutes"
  | "slippage_bps"
  | "focus_size"
  | "min_avg_r";
type TimeKey = "entry_start" | "entry_end" | "flat_by" | "report_at";

interface NumField {
  key: NumKey;
  label: string;
  hint?: string;
  unit?: string;
  integer?: boolean;
  /** Allow negatives (e.g. a minimum average R). */
  signed?: boolean;
}

/** Only the fields the user touched; numbers stay strings while typing. */
type Draft = Partial<Record<NumKey | TimeKey | "watchlist", string>> & {
  stop_rule?: DtStopRule;
  universe?: DtUniverse;
  protect_holdings?: boolean;
  allow_short?: boolean;
};

const RISK_FIELDS: NumField[] = [
  {
    key: "target_profit_pct",
    label: "Daily target profit",
    unit: "%",
    hint: "Of the day's starting equity. Reaching it books profits and stops for the day.",
  },
  { key: "max_daily_loss_pct", label: "Max daily loss", unit: "%", hint: "Stops for the day at this loss." },
  { key: "risk_per_trade_pct", label: "Risk per trade", unit: "%", hint: "Loss at the stop, as a share of equity." },
  { key: "max_position_pct", label: "Max position size", unit: "%", hint: "One position's value, as a share of equity." },
  { key: "max_trades_per_day", label: "Max trades per day", integer: true },
  { key: "max_open_positions", label: "Max open positions", integer: true },
];

const STRATEGY_FIELDS: NumField[] = [
  { key: "target_r", label: "Target", unit: "R", hint: "Target = entry + R × risk." },
  { key: "or_minutes", label: "Opening range", unit: "min", integer: true, hint: "Length of the opening range." },
  {
    key: "min_avg_r",
    label: "Min Time Machine average R",
    unit: "R",
    signed: true,
    hint: "Take a trade only when the replay's average R is above this.",
  },
];

const EXECUTION_FIELDS: NumField[] = [
  { key: "focus_size", label: "Stocks to focus", integer: true, hint: "Stocks analysed each morning." },
  { key: "slippage_bps", label: "Slippage", unit: "bps", hint: "Adverse fill versus the live price." },
];

const TIME_FIELDS: { key: TimeKey; label: string; hint: string }[] = [
  { key: "entry_start", label: "Entries from", hint: "First time a breakout can be bought." },
  { key: "entry_end", label: "Entries until", hint: "No new trades after this." },
  { key: "flat_by", label: "Flat by", hint: "Every intraday position is squared off." },
  { key: "report_at", label: "Daily report at", hint: "When the day's report is written." },
];

const ALL_NUM_FIELDS = [...RISK_FIELDS, ...STRATEGY_FIELDS, ...EXECUTION_FIELDS];

function validate(draft: Draft): Partial<Record<keyof Draft, string>> {
  const errors: Partial<Record<keyof Draft, string>> = {};
  for (const f of ALL_NUM_FIELDS) {
    const raw = draft[f.key];
    if (raw === undefined) continue;
    const n = Number(raw.trim());
    if (raw.trim() === "" || !Number.isFinite(n)) errors[f.key] = "Enter a number";
    else if (!f.signed && n < 0) errors[f.key] = "Can't be negative";
    else if (f.integer && !Number.isInteger(n)) errors[f.key] = "Enter a whole number";
  }
  for (const f of TIME_FIELDS) {
    const raw = draft[f.key];
    if (raw !== undefined && !/^\d{2}:\d{2}$/.test(raw)) errors[f.key] = "Use HH:MM";
  }
  return errors;
}

function toPatch(draft: Draft): Partial<DtSettings> {
  const patch: Partial<DtSettings> = {};
  for (const f of ALL_NUM_FIELDS) {
    const raw = draft[f.key];
    if (raw !== undefined) patch[f.key] = Number(raw.trim());
  }
  for (const f of TIME_FIELDS) {
    const raw = draft[f.key];
    if (raw !== undefined) patch[f.key] = raw;
  }
  if (draft.watchlist !== undefined) patch.watchlist = normalizeTickers(draft.watchlist);
  if (draft.stop_rule !== undefined) patch.stop_rule = draft.stop_rule;
  if (draft.universe !== undefined) patch.universe = draft.universe;
  if (draft.protect_holdings !== undefined) patch.protect_holdings = draft.protect_holdings;
  if (draft.allow_short !== undefined) patch.allow_short = draft.allow_short;
  return patch;
}

function Group({ title, description, children }: { title: string; description?: string; children: ReactNode }) {
  return (
    <section className="space-y-3">
      <div>
        <h4 className="text-[12px] font-semibold tracking-wide text-subtle uppercase">{title}</h4>
        {description && <p className="mt-0.5 text-xs text-muted">{description}</p>}
      </div>
      {children}
    </section>
  );
}

function summary(s: DtSettings): string {
  return [
    `Target ${s.target_profit_pct}%`,
    `max loss ${s.max_daily_loss_pct}%`,
    `risk ${s.risk_per_trade_pct}% a trade`,
    `up to ${s.max_trades_per_day} trades`,
    s.universe === "WATCHLIST" ? "watchlist" : "NIFTY 50",
    s.protect_holdings ? "holdings protected" : "holdings not protected",
  ].join(" · ");
}

export function SettingsPanel({ desk, readOnly }: { desk: DtDesk; readOnly: boolean }) {
  const settings = desk.settings;
  const [openPref, setOpenPref] = useLocalPreference<"1" | "0">("ren_daytrader_settings_open", "0");
  const open = openPref === "1";
  const [draft, setDraft] = useState<Draft>({});
  const save = useUpdateDeskSettings();
  const bodyId = useId();

  const errors = validate(draft);
  const dirty = Object.keys(draft).length;
  const hasErrors = Object.keys(errors).length > 0;

  const set = <K extends keyof Draft>(key: K, value: Draft[K]) => setDraft((d) => ({ ...d, [key]: value }));
  const numValue = (k: NumKey) => draft[k] ?? String(settings[k] ?? "");
  const timeValue = (k: TimeKey) => draft[k] ?? settings[k] ?? "";

  const onSave = () => {
    if (hasErrors) {
      toast.error("Fix the highlighted settings first");
      return;
    }
    save.mutate(toPatch(draft), { onSuccess: () => setDraft({}) });
  };

  const numField = (f: NumField) => (
    <Field key={f.key} label={f.label} hint={errors[f.key] ? undefined : f.hint} error={errors[f.key]}>
      <Input
        inputMode="decimal"
        value={numValue(f.key)}
        invalid={!!errors[f.key]}
        disabled={readOnly}
        onChange={(e) => set(f.key, e.target.value)}
        rightSlot={f.unit ? <span className="pr-1.5 text-xs text-subtle">{f.unit}</span> : undefined}
      />
    </Field>
  );

  return (
    <Card>
      <button
        type="button"
        aria-expanded={open}
        aria-controls={bodyId}
        onClick={() => setOpenPref(open ? "0" : "1")}
        className="flex w-full items-start justify-between gap-3 px-4 py-3 text-left"
      >
        <span className="flex min-w-0 items-start gap-2.5">
          <SlidersHorizontal className="mt-0.5 size-4 shrink-0 text-muted" aria-hidden />
          <span className="min-w-0">
            <span className="flex items-center gap-2 text-[13.5px] font-semibold text-fg">
              Settings
              {dirty > 0 && (
                <Badge tone="warning" size="xs">
                  Unsaved
                </Badge>
              )}
            </span>
            <span className="mt-0.5 block text-xs text-muted">{summary(settings)}</span>
          </span>
        </span>
        <ChevronDown className={cn("mt-0.5 size-4 shrink-0 text-muted transition-transform", open && "rotate-180")} aria-hidden />
      </button>

      {open && (
        <div id={bodyId} className="space-y-6 border-t border-border px-4 py-5">
          <Group title="Targets & risk">
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">{RISK_FIELDS.map(numField)}</div>
          </Group>

          <Group title="Strategy" description="Opening-range breakouts, checked by a Time Machine replay before every trade.">
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
              {STRATEGY_FIELDS.map(numField)}
              <Field label="Stop rule" hint="Where the protective stop goes.">
                <Select
                  value={draft.stop_rule ?? settings.stop_rule}
                  disabled={readOnly}
                  onChange={(e) => set("stop_rule", e.target.value as DtStopRule)}
                  options={(["or_mid", "or_low", "atr"] as const).map((v) => ({ value: v, label: STOP_RULE_LABEL[v] }))}
                />
              </Field>
            </div>
            <div className="grid gap-4 pt-1 sm:grid-cols-2">
              <Switch
                label="Protect holdings"
                description="Never sell stocks you already hold — only what the desk bought today."
                checked={draft.protect_holdings ?? settings.protect_holdings}
                disabled={readOnly}
                onCheckedChange={(v) => set("protect_holdings", v)}
              />
              <Switch
                label="Allow short selling"
                description="Let the engine sell short on breakdowns (intraday only, squared off by the flat-by time)."
                checked={draft.allow_short ?? settings.allow_short}
                disabled={readOnly}
                onCheckedChange={(v) => set("allow_short", v)}
              />
            </div>
          </Group>

          <Group title="Session times (IST)">
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
              {TIME_FIELDS.map((f) => (
                <Field key={f.key} label={f.label} hint={errors[f.key] ? undefined : f.hint} error={errors[f.key]}>
                  <Input
                    type="time"
                    value={timeValue(f.key)}
                    invalid={!!errors[f.key]}
                    disabled={readOnly}
                    onChange={(e) => set(f.key, e.target.value)}
                  />
                </Field>
              ))}
            </div>
          </Group>

          <Group title="Universe & execution">
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
              <Field label="Universe" hint="Watchlist tickers are scanned in addition to it.">
                <SegmentedControl<DtUniverse>
                  aria-label="Universe"
                  fullWidth
                  value={draft.universe ?? settings.universe}
                  onChange={(v) => !readOnly && set("universe", v)}
                  options={[
                    { value: "NIFTY50", label: "NIFTY 50" },
                    { value: "WATCHLIST", label: "Watchlist" },
                  ]}
                />
              </Field>
              {EXECUTION_FIELDS.map(numField)}
            </div>
            <Field label="Watchlist" hint="Comma-separated NSE tickers, e.g. RELIANCE.NS, TCS.NS (bare symbols get .NS).">
              <Input
                placeholder="RELIANCE.NS, TCS.NS, INFY.NS"
                value={draft.watchlist ?? (settings.watchlist ?? []).join(", ")}
                disabled={readOnly}
                onChange={(e) => set("watchlist", e.target.value)}
              />
            </Field>
          </Group>

          <div className="flex flex-wrap items-center justify-end gap-2 border-t border-border pt-4">
            {dirty > 0 && <span className="mr-auto text-xs text-muted">{dirty === 1 ? "1 unsaved change" : `${dirty} unsaved changes`}</span>}
            <Button variant="ghost" icon={<RotateCcw className="size-3.5" />} disabled={dirty === 0 || save.isPending} onClick={() => setDraft({})}>
              Discard
            </Button>
            <Button
              variant="primary"
              icon={<Save className="size-3.5" />}
              loading={save.isPending}
              disabled={readOnly || dirty === 0 || hasErrors}
              onClick={onSave}
            >
              Save settings
            </Button>
          </div>

          {/* Before the first funding the page's main call to action does this. */}
          {desk.exists && (
            <Group title="Simulation wallet">
              <FundWalletInline current={desk.wallet?.start_capital ?? 0} readOnly={readOnly} />
            </Group>
          )}
        </div>
      )}
    </Card>
  );
}
