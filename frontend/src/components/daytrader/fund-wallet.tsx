"use client";

import { Wallet } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Field, Input } from "@/components/ui/input";
import { confirm } from "@/components/ui/overlay";
import { toast } from "@/lib/toast";
import type { DtSettings } from "@/lib/types";
import { cn } from "@/lib/utils";
import { inr } from "./format";
import { useFundDesk } from "./use-daytrader";

const PRESETS = [50_000, 100_000, 500_000, 1_000_000];

/** "1,00,000" / "₹ 1e5" → 100000 (null when not a positive amount). */
function parseAmount(raw: string): number | null {
  const n = Number(raw.replace(/[₹,\s]/g, ""));
  return Number.isFinite(n) && n > 0 ? n : null;
}

function AmountForm({
  initial,
  submitLabel,
  confirmReset,
  readOnly,
  autoFocus,
}: {
  initial?: number;
  submitLabel: string;
  /** Ask before replacing an existing wallet. */
  confirmReset: boolean;
  readOnly: boolean;
  autoFocus?: boolean;
}) {
  const fund = useFundDesk();
  const [raw, setRaw] = useState(initial ? String(initial) : "");
  const amount = parseAmount(raw);
  const invalid = raw.trim() !== "" && amount === null;

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (amount === null) {
      toast.error("Enter an amount above ₹0");
      return;
    }
    if (confirmReset) {
      const ok = await confirm({
        title: `Reset the wallet to ${inr(amount, 0)}?`,
        description:
          "The simulation wallet's cash is set to this amount and the total P&L since funding starts over. The desk refuses this while positions are open.",
        confirmLabel: "Reset wallet",
      });
      if (!ok) return;
    }
    fund.mutate(amount);
  };

  return (
    <form onSubmit={(e) => void onSubmit(e)} className="space-y-2.5">
      <div className="flex flex-wrap items-end gap-2">
        <Field label="Simulation amount (₹)" className="min-w-[180px] flex-1" error={invalid ? "Enter a positive amount in rupees" : undefined}>
          <Input
            inputMode="decimal"
            placeholder="1,00,000"
            value={raw}
            invalid={invalid}
            disabled={readOnly}
            autoFocus={autoFocus}
            onChange={(e) => setRaw(e.target.value)}
            leftIcon={<span className="text-[13px] font-medium">₹</span>}
          />
        </Field>
        <Button type="submit" variant="primary" loading={fund.isPending} disabled={readOnly || amount === null}>
          {submitLabel}
        </Button>
      </div>
      <div className="flex flex-wrap items-center gap-1.5">
        {PRESETS.map((p) => (
          <button
            key={p}
            type="button"
            disabled={readOnly}
            onClick={() => setRaw(String(p))}
            className={cn(
              "h-7 rounded-full border px-2.5 text-xs font-medium tabular-nums transition-colors disabled:opacity-50",
              amount === p ? "border-fg bg-surface-2 text-fg" : "border-border text-muted hover:border-border-strong hover:text-fg",
            )}
          >
            {inr(p, 0)}
          </button>
        ))}
      </div>
    </form>
  );
}

function howItWorks(s: DtSettings | undefined): { time: string; text: string }[] {
  const orMinutes = s?.or_minutes ?? 15;
  return [
    { time: "09:15", text: `Builds each stock's ${orMinutes}-minute opening range.` },
    { time: s?.entry_start ?? "09:30", text: "Morning scan: news, opening ranges and a Time Machine replay for every focus stock." },
    {
      time: `${s?.entry_start ?? "09:30"}–${s?.entry_end ?? "14:45"}`,
      text: "Opening-range breakouts are checked, sized and risk-checked, then bought at the live price.",
    },
    { time: s?.flat_by ?? "15:15", text: "Every intraday position is squared off." },
    { time: s?.report_at ?? "17:30", text: "Writes the daily report with charts." },
  ];
}

/** The main call to action before the desk exists. */
export function FundWalletHero({ settings, readOnly }: { settings?: DtSettings; readOnly: boolean }) {
  return (
    <Card className="overflow-hidden">
      <div className="grid gap-0 md:grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)]">
        <div className="space-y-4 p-5 sm:p-6">
          <span className="flex size-11 items-center justify-center rounded-xl border border-border bg-surface-2 text-muted">
            <Wallet className="size-5" />
          </span>
          <div>
            <h2 className="font-serif-display text-[26px] leading-tight text-fg">Fund the simulation wallet</h2>
            <p className="mt-1.5 max-w-md text-[13px] leading-relaxed text-muted">
              Put a simulation amount in the Day Trader&apos;s wallet. Trades fill at live NSE prices with slippage and
              intraday charges, but it&apos;s simulated money — nothing touches a real broker.
            </p>
          </div>
          <AmountForm initial={100_000} submitLabel="Set simulation amount" confirmReset={false} readOnly={readOnly} />
        </div>
        <div className="border-t border-border bg-surface-2/50 p-5 sm:p-6 md:border-t-0 md:border-l">
          <p className="text-[11px] font-medium tracking-wide text-subtle uppercase">A trading day, in IST</p>
          <ol className="mt-3 space-y-3">
            {howItWorks(settings).map((s, i) => (
              <li key={i} className="flex gap-3 text-[13px]">
                <span className="w-[92px] shrink-0 font-medium text-fg tabular-nums">{s.time}</span>
                <span className="text-muted">{s.text}</span>
              </li>
            ))}
          </ol>
          <p className="mt-4 text-xs text-subtle">The engine only trades after you press Start, and stops when you press Stop.</p>
        </div>
      </div>
    </Card>
  );
}

/** Re-fund (reset) the wallet later, from the settings panel. */
export function FundWalletInline({ current, readOnly }: { current: number; readOnly: boolean }) {
  return (
    <div className="space-y-2">
      <p className="text-xs text-muted">
        Sets the wallet&apos;s cash to a new amount (currently funded with {inr(current, 0)}). Refused while positions are open.
      </p>
      <AmountForm submitLabel="Reset wallet" confirmReset readOnly={readOnly} />
    </div>
  );
}
