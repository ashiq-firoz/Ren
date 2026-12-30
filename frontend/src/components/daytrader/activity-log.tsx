"use client";

import {
  Activity,
  ArrowDownRight,
  ArrowUpRight,
  Ban,
  FileText,
  Info,
  Radar,
  ShieldAlert,
  TriangleAlert,
  Zap,
  type LucideIcon,
} from "lucide-react";
import { Card, CardHeader } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/feedback";
import type { DtDesk, DtEventKind } from "@/lib/types";
import { cn } from "@/lib/utils";
import { istTime, shortSymbol } from "./format";

const KIND: Record<DtEventKind, { icon: LucideIcon; tint: string; label: string }> = {
  info: { icon: Info, tint: "tint-neutral", label: "Info" },
  scan: { icon: Radar, tint: "tint-info", label: "Scan" },
  signal: { icon: Zap, tint: "tint-accent", label: "Signal" },
  buy: { icon: ArrowUpRight, tint: "tint-success", label: "Buy" },
  sell: { icon: ArrowDownRight, tint: "tint-info", label: "Sell" },
  skip: { icon: Ban, tint: "tint-neutral", label: "Skip" },
  risk: { icon: ShieldAlert, tint: "tint-warning", label: "Risk" },
  report: { icon: FileText, tint: "tint-accent", label: "Report" },
  error: { icon: TriangleAlert, tint: "tint-danger", label: "Error" },
};

export function ActivityLog({ desk }: { desk: DtDesk }) {
  const events = desk.activity ?? [];
  return (
    <Card className="overflow-hidden">
      <CardHeader
        icon={<Activity />}
        title="Activity"
        description={events.length ? `Today's engine log · ${events.length} event${events.length === 1 ? "" : "s"}, newest first` : "Today's engine log"}
      />
      {events.length === 0 ? (
        <EmptyState compact icon={<Activity />} title="Quiet so far" description="Scans, signals, fills and risk checks are logged here as they happen." />
      ) : (
        <ol className="max-h-[440px] divide-y divide-border overflow-y-auto">
          {events.map((e, i) => {
            const meta = KIND[e.kind] ?? KIND.info;
            const Icon = meta.icon;
            return (
              <li key={`${e.time}-${i}`} className="flex items-start gap-3 px-4 py-2.5">
                <span
                  className={cn("mt-0.5 flex size-6 shrink-0 items-center justify-center rounded-md [&_svg]:size-3.5", meta.tint)}
                  title={meta.label}
                >
                  <Icon aria-hidden />
                  <span className="sr-only">{meta.label}</span>
                </span>
                <div className="min-w-0 flex-1 text-[13px] leading-snug">
                  {e.symbol && (
                    <span className="mr-1.5 rounded bg-surface-2 px-1 py-px font-mono text-[11.5px] text-fg" title={e.symbol}>
                      {shortSymbol(e.symbol)}
                    </span>
                  )}
                  <span className={cn(e.kind === "error" ? "text-danger" : "text-fg")}>{e.text}</span>
                </div>
                <time dateTime={e.time} className="shrink-0 pt-0.5 text-[11.5px] text-subtle tabular-nums">
                  {istTime(e.time, true)}
                </time>
              </li>
            );
          })}
        </ol>
      )}
    </Card>
  );
}
