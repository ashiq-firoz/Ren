"use client";

import { FlaskConical, Play, Square } from "lucide-react";
import { PageHeader } from "@/components/shell/page-header";
import { Badge, StatusDot } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { confirm } from "@/components/ui/overlay";
import type { DtDesk } from "@/lib/types";
import { pluralize } from "@/lib/utils";
import { istDateTime, istTime, phaseMeta } from "./format";
import { useStartDesk, useStopDesk } from "./use-daytrader";

function StartStop({ desk, readOnly }: { desk: DtDesk | undefined; readOnly: boolean }) {
  const start = useStartDesk();
  const stop = useStopDesk();
  const running = !!desk?.running;
  const funded = !!desk?.exists && (desk.wallet?.cash ?? 0) > 0;
  const startBlocked = !desk ? "Loading the desk…" : running ? "Already running" : !funded ? "Fund the wallet first" : readOnly ? "Viewers can't trade" : "";

  const onStop = async () => {
    if (!desk) return;
    const open = desk.positions?.length ?? 0;
    const ok = await confirm({
      title: "Stop the Day Trader?",
      description:
        open > 0
          ? `No new trades will be taken, and ${pluralize(open, "open position")} will be squared off at the live price.`
          : "No new trades will be taken. Any open positions are squared off at the live price.",
      confirmLabel: open > 0 ? "Stop and square off" : "Stop",
      danger: true,
    });
    if (ok) stop.mutate(true);
  };

  return (
    <>
      <Button
        variant="primary"
        size="lg"
        icon={<Play className="size-4" />}
        loading={start.isPending}
        disabled={!!startBlocked || stop.isPending}
        title={startBlocked || "Trade on live NSE prices with the simulation wallet"}
        onClick={() => start.mutate()}
      >
        Start trading
      </Button>
      <Button
        variant="danger-outline"
        size="lg"
        icon={<Square className="size-3.5" />}
        loading={stop.isPending}
        disabled={!running || readOnly || start.isPending}
        title={!running ? "The desk isn't running" : "Stop new entries and square off open positions"}
        onClick={() => void onStop()}
      >
        Stop
      </Button>
    </>
  );
}

function RunningState({ desk }: { desk: DtDesk }) {
  if (desk.running) {
    return (
      <span className="inline-flex items-center gap-1.5 text-[13px] font-medium text-success">
        <StatusDot tone="success" pulse />
        Running{desk.started_at ? ` since ${istDateTime(desk.started_at, desk.today?.date)} IST` : ""}
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1.5 text-[13px] text-muted">
      <StatusDot tone="idle" />
      Stopped{desk.stopped_at ? ` at ${istDateTime(desk.stopped_at, desk.today?.date)} IST` : ""}
    </span>
  );
}

export function DeskHeader({ desk, readOnly }: { desk: DtDesk | undefined; readOnly: boolean }) {
  const phase = desk ? phaseMeta(desk.today?.phase) : null;
  const market = desk?.market;
  return (
    <PageHeader
      title="Day Trader"
      description="A paper day-trading desk: a rules engine trades NSE stocks at live prices with your simulation wallet, from the opening range to the flat-by time, after you press Start."
      actions={<StartStop desk={desk} readOnly={readOnly} />}
    >
      <div className="mt-4 flex flex-wrap items-center gap-x-3 gap-y-2">
        <Badge tone="warning" size="md" icon={<FlaskConical />}>
          Simulation · live NSE prices
        </Badge>
        {desk &&
          (desk.exists ? (
            <RunningState desk={desk} />
          ) : (
            <span className="inline-flex items-center gap-1.5 text-[13px] text-muted">
              <StatusDot tone="idle" />
              Wallet not funded
            </span>
          ))}
        {/* "Stopped" already says it all when the engine isn't started. */}
        {phase && desk?.today?.phase !== "stopped" && (
          <Badge tone={phase.tone} size="md" dot>
            {phase.label}
          </Badge>
        )}
      </div>
      {desk?.today?.status_line && <p className="mt-2 text-[13.5px] text-fg">{desk.today.status_line}</p>}
      {market && (
        <p className="mt-1 text-xs text-muted">
          NSE {market.open}–{market.close} IST
          {market.now_ist ? ` · now ${istTime(market.now_ist)} IST` : ""}
          {market.source ? ` · prices from ${market.source}` : ""}
        </p>
      )}
    </PageHeader>
  );
}
