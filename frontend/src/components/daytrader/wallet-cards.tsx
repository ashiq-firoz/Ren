"use client";

import { Coins, Flag, OctagonX, Receipt, TrendingDown, TrendingUp, Wallet } from "lucide-react";
import type { ReactNode } from "react";
import { Badge } from "@/components/ui/badge";
import { ProgressBar } from "@/components/ui/feedback";
import type { DtDesk } from "@/lib/types";
import { cn } from "@/lib/utils";
import { inr, pct, pnlClass, signedInr, targetFraction } from "./format";

function Stat({
  label,
  value,
  sub,
  icon,
  tone,
  className,
  children,
}: {
  label: string;
  value: ReactNode;
  sub?: ReactNode;
  icon: ReactNode;
  tone?: "success" | "danger" | "warning";
  className?: string;
  children?: ReactNode;
}) {
  return (
    <div className={cn("flex min-w-0 flex-col justify-between gap-3 rounded-card border border-border bg-surface p-4", className)}>
      <div className="flex items-center justify-between gap-2 text-muted">
        <span className="text-[12.5px]">{label}</span>
        <span
          className={cn(
            "flex size-7 shrink-0 items-center justify-center rounded-md [&_svg]:size-3.5",
            tone === "success" ? "tint-success" : tone === "danger" ? "tint-danger" : tone === "warning" ? "tint-warning" : "bg-surface-2",
          )}
        >
          {icon}
        </span>
      </div>
      <div className="min-w-0">
        <p className="truncate text-[24px] leading-none font-semibold tracking-tight text-fg tabular-nums">{value}</p>
        {sub && <div className="mt-1.5 text-xs text-muted">{sub}</div>}
        {children}
      </div>
    </div>
  );
}

function TodayCard({ desk }: { desk: DtDesk }) {
  const t = desk.today;
  const frac = targetFraction(t);
  const startEquity = t.start_equity ?? desk.wallet.equity;
  const lossLimit = (startEquity * (desk.settings?.max_daily_loss_pct ?? 0)) / 100;
  const losing = t.pnl < 0;
  const lossUsed = losing && lossLimit > 0 ? Math.min(1, -t.pnl / lossLimit) : 0;
  return (
    <Stat
      label="Today's P&L vs target"
      icon={t.pnl < 0 ? <TrendingDown /> : <TrendingUp />}
      tone={t.target_hit ? "success" : t.loss_limit_hit ? "danger" : undefined}
      className="col-span-2"
      value={
        <span className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
          <span className={pnlClass(t.pnl)}>{signedInr(t.pnl)}</span>
          <span className={cn("text-sm font-medium", pnlClass(t.pnl))}>{pct(t.pnl_pct, { signed: true })}</span>
        </span>
      }
    >
      <div className="mt-3 space-y-1.5">
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
          <span className="text-muted">
            Target <span className="font-medium text-fg">{pct(t.target_pct, { digits: t.target_pct % 1 === 0 ? 0 : 1 })}</span> ·{" "}
            <span className="font-medium text-fg tabular-nums">{inr(t.target_amount, 0)}</span>
          </span>
          <span className="flex items-center gap-1.5">
            {t.target_hit && (
              <Badge tone="success" icon={<Flag />}>
                Target hit
              </Badge>
            )}
            {t.loss_limit_hit && (
              <Badge tone="danger" icon={<OctagonX />}>
                Loss limit hit
              </Badge>
            )}
            {!t.target_hit && !t.loss_limit_hit && (
              <span className="text-muted tabular-nums">{Math.round(Math.max(0, frac) * 100)}% of target</span>
            )}
          </span>
        </div>
        <ProgressBar value={(t.target_hit ? 1 : Math.max(0, frac)) * 100} tone="success" size="md" label="Progress to today's target" />
        {losing && lossLimit > 0 && (
          <div className="flex items-center gap-2 pt-0.5">
            <ProgressBar value={lossUsed * 100} tone="danger" size="xs" label="Share of today's loss limit used" className="flex-1" />
            <span className="shrink-0 text-[11.5px] text-danger tabular-nums">
              {Math.round(lossUsed * 100)}% of the {pct(desk.settings?.max_daily_loss_pct, { digits: 1 })} loss limit
            </span>
          </div>
        )}
        <p className="text-xs text-muted tabular-nums">
          Realized <span className={pnlClass(t.realized_pnl)}>{signedInr(t.realized_pnl)}</span> · Unrealized{" "}
          <span className={pnlClass(t.unrealized_pnl)}>{signedInr(t.unrealized_pnl)}</span>
          {t.start_equity !== null && <> · Day started at {inr(t.start_equity, 0)}</>}
        </p>
      </div>
    </Stat>
  );
}

export function WalletCards({ desk }: { desk: DtDesk }) {
  const w = desk.wallet;
  const t = desk.today;
  const decided = t.wins + t.losses;
  return (
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-3">
      <Stat
        label="Cash"
        icon={<Wallet />}
        value={inr(w.cash)}
        sub={
          <span className="tabular-nums">
            Positions {inr(w.positions_value, 0)} · Holdings {inr(w.holdings_value, 0)}
          </span>
        }
      />
      <Stat label="Equity" icon={<Coins />} value={inr(w.equity)} sub={<span className="tabular-nums">Funded with {inr(w.start_capital, 0)}</span>} />
      <Stat
        label="Total P&L since funding"
        icon={w.total_pnl < 0 ? <TrendingDown /> : <TrendingUp />}
        tone={w.total_pnl > 0 ? "success" : w.total_pnl < 0 ? "danger" : undefined}
        className="col-span-2 lg:col-span-1"
        value={<span className={pnlClass(w.total_pnl)}>{signedInr(w.total_pnl)}</span>}
        sub={<span className={cn("font-medium tabular-nums", pnlClass(w.total_pnl_pct))}>{pct(w.total_pnl_pct, { signed: true })}</span>}
      />
      <TodayCard desk={desk} />
      <Stat
        label="Trades today"
        icon={<Receipt />}
        className="col-span-2 lg:col-span-1"
        value={
          <span>
            {t.trades}
            {desk.settings?.max_trades_per_day ? (
              <span className="text-sm font-medium text-muted"> / {desk.settings.max_trades_per_day}</span>
            ) : null}
          </span>
        }
        sub={
          <span className="tabular-nums">
            <span className="text-success">{t.wins} won</span> · <span className="text-danger">{t.losses} lost</span>
            {decided > 0 && <> · {Math.round((t.wins / decided) * 100)}% win rate</>}
            <br />
            Charges {inr(t.charges)}
          </span>
        }
      />
    </div>
  );
}
