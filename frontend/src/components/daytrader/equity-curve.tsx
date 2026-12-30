"use client";

import { ChartLine } from "lucide-react";
import { useState, type KeyboardEvent, type PointerEvent } from "react";
import { useElementWidth } from "@/components/charts/charts";
import { Card, CardHeader } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/feedback";
import type { DtDesk } from "@/lib/types";
import { cn } from "@/lib/utils";
import { inr, istTime, pnlClass, signedInr } from "./format";

const H = 200;
const TOP = 12;
const BOTTOM = 22;
const LEFT = 68;
const RIGHT = 12;

/** Today's equity, one point per engine tick: a single line against the day's starting equity. */
export function EquityCurve({ desk }: { desk: DtDesk }) {
  const [setRef, width] = useElementWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);

  const points = (desk.equity_curve ?? [])
    .map((p) => ({ t: new Date(p.time).getTime(), time: p.time, equity: p.equity }))
    .filter((p) => Number.isFinite(p.t) && Number.isFinite(p.equity))
    .sort((a, b) => a.t - b.t);
  const n = points.length;
  const base = desk.today?.start_equity ?? (n ? points[0].equity : desk.wallet?.equity ?? 0);
  const targetLine = desk.today?.target_amount ? base + desk.today.target_amount : null;
  const lossLine = desk.settings?.max_daily_loss_pct ? base * (1 - desk.settings.max_daily_loss_pct / 100) : null;

  const values = [base, ...points.map((p) => p.equity)];
  let lo = Math.min(...values);
  let hi = Math.max(...values);
  if (hi - lo < Math.max(1, Math.abs(base) * 0.001)) {
    const pad = Math.max(1, Math.abs(base) * 0.002);
    lo -= pad;
    hi += pad;
  }
  const span = hi - lo;
  lo -= span * 0.08;
  hi += span * 0.08;

  const t0 = n ? points[0].t : 0;
  const t1 = n ? points[n - 1].t : 1;
  const plotW = Math.max(0, width - LEFT - RIGHT);
  const x = (t: number) => LEFT + (t1 === t0 ? plotW / 2 : ((t - t0) / (t1 - t0)) * plotW);
  const y = (v: number) => TOP + (1 - (v - lo) / (hi - lo)) * (H - TOP - BOTTOM);
  const path = points.map((p, i) => `${i === 0 ? "M" : "L"}${x(p.t).toFixed(1)},${y(p.equity).toFixed(1)}`).join(" ");
  const last = n ? points[n - 1] : null;
  const up = last ? last.equity >= base : true;
  const stroke = up ? "var(--success)" : "var(--danger)";
  const inRange = (v: number | null): v is number => v !== null && v >= lo && v <= hi;

  const onPointer = (e: PointerEvent<SVGRectElement>) => {
    if (n === 0) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const px = e.clientX - rect.left + LEFT;
    let best = 0;
    for (let i = 1; i < n; i++) if (Math.abs(x(points[i].t) - px) < Math.abs(x(points[best].t) - px)) best = i;
    setHover(best);
  };
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (n === 0) return;
    if (e.key === "ArrowRight") {
      e.preventDefault();
      setHover((h) => (h === null ? 0 : Math.min(n - 1, h + 1)));
    } else if (e.key === "ArrowLeft") {
      e.preventDefault();
      setHover((h) => (h === null ? n - 1 : Math.max(0, h - 1)));
    } else if (e.key === "Escape") setHover(null);
  };

  const hovered = hover !== null ? points[hover] : null;
  const change = last ? last.equity - base : 0;

  return (
    <Card>
      <CardHeader
        icon={<ChartLine />}
        title="Equity curve · today"
        description={last ? `Last tick ${istTime(last.time)} IST · dashed line = the day's starting equity` : "One point per engine tick"}
        actions={
          last ? (
            <span className="text-right text-[13px] tabular-nums">
              <span className="font-semibold text-fg">{inr(last.equity)}</span>{" "}
              <span className={cn("font-medium", pnlClass(change))}>{signedInr(change)}</span>
            </span>
          ) : undefined
        }
      />
      {n === 0 ? (
        <EmptyState compact icon={<ChartLine />} title="No ticks yet today" description="The curve fills in as the engine marks the wallet to live prices." />
      ) : (
        <div className="px-3 pt-3 pb-2">
          <div
            ref={setRef}
            tabIndex={0}
            role="img"
            aria-label={`Equity today: from ${inr(base)} to ${inr(last?.equity)}. Use the arrow keys to read values.`}
            onKeyDown={onKeyDown}
            onBlur={() => setHover(null)}
            className="relative rounded-md outline-offset-4"
            style={{ height: H }}
          >
            {width > 0 && (
              <svg width={width} height={H} className="block overflow-visible">
                {/* Y ticks */}
                {[lo + (hi - lo) * 0.1, (lo + hi) / 2, hi - (hi - lo) * 0.1].map((v, i) => (
                  <g key={i}>
                    <line x1={LEFT} x2={width - RIGHT} y1={y(v)} y2={y(v)} stroke="var(--border)" strokeWidth={1} />
                    <text x={LEFT - 8} y={y(v)} dy="0.32em" textAnchor="end" className="fill-[var(--text-subtle)] text-[10.5px] tabular-nums">
                      {inr(v, 0)}
                    </text>
                  </g>
                ))}
                {/* Reference lines: start, target, loss limit (only when they fall in view) */}
                <line x1={LEFT} x2={width - RIGHT} y1={y(base)} y2={y(base)} stroke="var(--text-subtle)" strokeWidth={1} strokeDasharray="4 4" />
                {inRange(targetLine) && (
                  <g>
                    <line x1={LEFT} x2={width - RIGHT} y1={y(targetLine)} y2={y(targetLine)} stroke="var(--success)" strokeWidth={1} strokeDasharray="2 4" />
                    <text x={width - RIGHT} y={y(targetLine) - 4} textAnchor="end" className="fill-[var(--success)] text-[10px]">
                      Target
                    </text>
                  </g>
                )}
                {inRange(lossLine) && (
                  <g>
                    <line x1={LEFT} x2={width - RIGHT} y1={y(lossLine)} y2={y(lossLine)} stroke="var(--danger)" strokeWidth={1} strokeDasharray="2 4" />
                    <text x={width - RIGHT} y={y(lossLine) + 11} textAnchor="end" className="fill-[var(--danger)] text-[10px]">
                      Loss limit
                    </text>
                  </g>
                )}
                {/* Area wash + line */}
                {n > 1 && (
                  <path
                    d={`${path} L${x(points[n - 1].t).toFixed(1)},${y(base).toFixed(1)} L${x(points[0].t).toFixed(1)},${y(base).toFixed(1)} Z`}
                    fill={stroke}
                    opacity={0.08}
                  />
                )}
                <path d={path} fill="none" stroke={stroke} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
                {/* Crosshair + markers */}
                {hovered && (
                  <line x1={x(hovered.t)} x2={x(hovered.t)} y1={TOP} y2={H - BOTTOM} stroke="var(--border-strong)" strokeWidth={1} />
                )}
                {[n - 1, ...(hover !== null && hover !== n - 1 ? [hover] : [])].map((i) => (
                  <circle key={i} cx={x(points[i].t)} cy={y(points[i].equity)} r={4} fill={stroke} stroke="var(--surface)" strokeWidth={2} />
                ))}
                {/* X axis: first and last tick */}
                <text x={x(points[0].t)} y={H - 6} textAnchor={n > 1 ? "start" : "middle"} className="fill-[var(--text-subtle)] text-[10.5px] tabular-nums">
                  {istTime(points[0].time)}
                </text>
                {n > 1 && (
                  <text x={x(points[n - 1].t)} y={H - 6} textAnchor="end" className="fill-[var(--text-subtle)] text-[10.5px] tabular-nums">
                    {istTime(points[n - 1].time)}
                  </text>
                )}
                {/* Hit area */}
                <rect
                  x={LEFT}
                  y={TOP}
                  width={plotW}
                  height={H - TOP - BOTTOM}
                  fill="transparent"
                  onPointerMove={onPointer}
                  onPointerEnter={onPointer}
                  onPointerLeave={() => setHover(null)}
                />
              </svg>
            )}
            {hovered && (
              <div
                className="pointer-events-none absolute top-0 z-10 w-max -translate-x-1/2 rounded-lg border border-border bg-surface px-3 py-2 shadow-popover"
                style={{ left: Math.min(Math.max(x(hovered.t), 90), width - 90) }}
                role="status"
              >
                <p className="text-[11px] text-muted">{istTime(hovered.time, true)} IST</p>
                <p className="mt-0.5 text-[12.5px] font-semibold text-fg tabular-nums">{inr(hovered.equity)}</p>
                <p className={cn("text-[11.5px] tabular-nums", pnlClass(hovered.equity - base))}>{signedInr(hovered.equity - base)} today</p>
              </div>
            )}
          </div>
        </div>
      )}
    </Card>
  );
}
