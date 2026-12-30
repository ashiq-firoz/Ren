"use client";

import { ExternalLink, History, Newspaper, Radar, ScanSearch } from "lucide-react";
import { HBarList } from "@/components/charts/charts";
import { Badge, type BadgeTone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { EmptyState, ProgressBar } from "@/components/ui/feedback";
import type { DtDesk, DtFocus, DtTimeMachine } from "@/lib/types";
import { cn } from "@/lib/utils";
import { ChartFigure } from "./chart-image";
import { focusStatusMeta, istDateTime, pct, pnlClass, price, prob, rMultiple, shortSymbol } from "./format";
import { useScanDesk } from "./use-daytrader";

function score(v: number): string {
  if (!Number.isFinite(v)) return "—";
  return Math.abs(v) >= 10 ? v.toFixed(0) : v.toFixed(2);
}

function tmTone(tm: DtTimeMachine, minAvgR: number): BadgeTone {
  return tm.avg_R > minAvgR ? "success" : "danger";
}

const safeLink = (link: string | null | undefined) => (link && /^https?:\/\//i.test(link) ? link : null);

function TimeMachineBox({ tm, minAvgR }: { tm: DtTimeMachine; minAvgR: number }) {
  return (
    <div className="rounded-lg border border-border bg-surface-2/40 p-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="inline-flex items-center gap-1.5 text-[11px] font-medium tracking-wide text-subtle uppercase">
          <History className="size-3" aria-hidden /> Time Machine
        </span>
        <Badge tone={tmTone(tm, minAvgR)} size="xs" title={tm.verdict}>
          {tm.verdict || "—"}
        </Badge>
      </div>
      <dl className="mt-2 grid grid-cols-3 gap-2 text-[12.5px]">
        <div>
          <dt className="text-[11px] text-muted">P(target)</dt>
          <dd className="font-semibold text-success tabular-nums">{prob(tm.p_target)}</dd>
        </div>
        <div>
          <dt className="text-[11px] text-muted">P(stop)</dt>
          <dd className="font-semibold text-danger tabular-nums">{prob(tm.p_stop)}</dd>
        </div>
        <div>
          <dt className="text-[11px] text-muted">Avg R</dt>
          <dd className={cn("font-semibold tabular-nums", pnlClass(tm.avg_R))}>{rMultiple(tm.avg_R)}</dd>
        </div>
      </dl>
      <p className="mt-1.5 text-[11.5px] text-muted tabular-nums">
        Plan {price(tm.entry)} · stop {price(tm.stop)} · target {price(tm.target)}
        {tm.replays ? ` · ${tm.replays.toLocaleString("en-IN")} replays` : ""}
      </p>
      {tm.history && <p className="mt-0.5 text-[11.5px] text-subtle">{tm.history}</p>}
    </div>
  );
}

function FocusItem({ f, minAvgR, today }: { f: DtFocus; minAvgR: number; today: string | null }) {
  const status = focusStatusMeta(f.status);
  const latest = f.news?.latest ?? null;
  const link = safeLink(latest?.link);
  return (
    <li className="px-4 py-3.5">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
            <span className="text-xs text-subtle tabular-nums">#{f.rank}</span>
            <span className="text-[14px] font-semibold text-fg" title={f.symbol}>
              {shortSymbol(f.symbol)}
            </span>
            {f.name && <span className="max-w-[220px] truncate text-xs text-muted">{f.name}</span>}
            <Badge tone={status.tone} size="xs">
              {status.label}
            </Badge>
            <span className="text-[11.5px] text-subtle tabular-nums">score {score(f.score)}</span>
          </div>
          {f.skip_reason && <p className="mt-1 text-xs text-warning">{f.skip_reason}</p>}
        </div>
        <div className="shrink-0 text-right">
          <p className="text-[13px] font-medium text-fg tabular-nums">{price(f.last_price)}</p>
          <p className={cn("text-xs tabular-nums", pnlClass(f.change_pct))}>{pct(f.change_pct, { signed: true })}</p>
        </div>
      </div>

      <div className="mt-2.5 grid gap-3 md:grid-cols-2">
        <div className="min-w-0 space-y-1.5">
          {f.reasons?.length > 0 && (
            <ul className="list-disc space-y-0.5 pl-4 text-[12.5px] text-muted marker:text-subtle">
              {f.reasons.map((r, i) => (
                <li key={i}>{r}</li>
              ))}
            </ul>
          )}
          {(f.or_low !== null || f.or_high !== null) && (
            <p className="text-[12px] text-muted tabular-nums">
              Opening range {price(f.or_low)} – {price(f.or_high)}
            </p>
          )}
        </div>
        {f.tm ? (
          <TimeMachineBox tm={f.tm} minAvgR={minAvgR} />
        ) : (
          <p className="self-start rounded-lg border border-dashed border-border px-2.5 py-2 text-xs text-muted">
            No Time Machine replay yet.
          </p>
        )}
      </div>

      {(f.news?.count > 0 || (f.news?.tags?.length ?? 0) > 0) && (
        <div className="mt-2.5 flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs">
          <span className="inline-flex items-center gap-1 text-muted">
            <Newspaper className="size-3.5" aria-hidden />
            {f.news.count} headline{f.news.count === 1 ? "" : "s"}
          </span>
          {f.news.tags?.map((t) => (
            <Badge key={t} tone="outline" size="xs">
              {t}
            </Badge>
          ))}
        </div>
      )}
      {latest && (
        <p className="mt-1 min-w-0 text-[12.5px] leading-snug">
          {link ? (
            <a
              href={link}
              target="_blank"
              rel="noopener noreferrer"
              className="inline text-fg underline decoration-border-strong underline-offset-2 hover:decoration-fg"
            >
              {latest.title}
              <ExternalLink className="ml-1 inline size-3 align-[-1px] text-subtle" aria-hidden />
            </a>
          ) : (
            <span className="text-fg">{latest.title}</span>
          )}
          {(latest.source || latest.time) && (
            <span className="text-subtle">
              {" "}
              · {[latest.source, latest.time ? `${istDateTime(latest.time, today)} IST` : null].filter(Boolean).join(" · ")}
            </span>
          )}
        </p>
      )}
    </li>
  );
}

export function FocusPanel({ desk, readOnly }: { desk: DtDesk; readOnly: boolean }) {
  const scan = useScanDesk();
  const focus = desk.focus ?? [];
  const minAvgR = desk.settings?.min_avg_r ?? 0;
  return (
    <Card className="overflow-hidden">
      <CardHeader
        icon={<Radar />}
        title="Stocks to focus"
        description={
          scan.isPending
            ? "Scanning the universe, news and opening ranges, then replaying each plan — about a minute."
            : focus.length
              ? `Today's ${focus.length} best setups, ranked by score`
              : "The morning scan ranks the universe and picks the best setups"
        }
        actions={
          <Button
            size="sm"
            variant="secondary"
            icon={<ScanSearch className="size-3.5" />}
            loading={scan.isPending}
            disabled={readOnly}
            onClick={() => scan.mutate()}
          >
            {scan.isPending ? "Analysing…" : "Run analysis now"}
          </Button>
        }
      />
      {scan.isPending && <ProgressBar indeterminate size="xs" className="rounded-none" label="Running the analysis" />}
      {focus.length === 0 ? (
        <EmptyState
          compact
          icon={<Radar />}
          title="No focus list yet"
          description="It's built at the 09:30 morning scan. Run the analysis now to see one for the latest session — it works outside market hours too."
        />
      ) : (
        <>
          <div className="border-b border-border px-4 py-4">
            <HBarList
              items={focus.map((f) => {
                const status = focusStatusMeta(f.status);
                return {
                  id: f.symbol,
                  label: shortSymbol(f.symbol),
                  value: f.score,
                  valueLabel: score(f.score),
                  secondary: status.label,
                  color: status.color,
                  title: f.name ?? f.symbol,
                };
              })}
            />
          </div>
          <ul className={cn("divide-y divide-border", scan.isPending && "opacity-60 transition-opacity")}>
            {focus.map((f) => (
              <FocusItem key={f.symbol} f={f} minAvgR={minAvgR} today={desk.today?.date ?? null} />
            ))}
          </ul>
        </>
      )}
    </Card>
  );
}

export function TimeMachineCharts({ desk }: { desk: DtDesk }) {
  const focus = desk.focus ?? [];
  const charted = focus.filter((f) => f.chart);
  const minAvgR = desk.settings?.min_avg_r ?? 0;
  const day = desk.today?.date ?? "";
  if (!desk.focus_chart && charted.length === 0) return null;
  return (
    <Card className="overflow-hidden">
      <CardHeader
        icon={<History />}
        title="Time Machine charts"
        description="Each focus stock's plan replayed over its own history: where price went after similar setups. Click a chart to enlarge it."
      />
      <div className="grid gap-3 p-4 sm:grid-cols-2 2xl:grid-cols-3">
        {desk.focus_chart && (
          <ChartFigure
            path={desk.focus_chart}
            alt="Focus scores chart"
            version={`${day}:${focus.map((f) => `${f.symbol}=${f.score}`).join(",")}`}
            caption={<span className="font-medium text-fg">Focus scores</span>}
          />
        )}
        {charted.map((f) => (
          <ChartFigure
            key={f.symbol}
            path={f.chart as string}
            alt={`Time Machine chart for ${f.symbol}`}
            version={`${day}:${f.score}:${f.tm?.seed ?? ""}:${f.tm?.replays ?? ""}:${f.tm?.avg_R ?? ""}`}
            caption={
              <>
                <span className="font-medium text-fg" title={f.symbol}>
                  {shortSymbol(f.symbol)}
                </span>
                {f.tm ? (
                  <>
                    <Badge tone={tmTone(f.tm, minAvgR)} size="xs" className="min-w-0" title={f.tm.verdict}>
                      {f.tm.verdict || "—"}
                    </Badge>
                    <span className="ml-auto shrink-0 text-[11.5px] text-muted tabular-nums">
                      P(target) {prob(f.tm.p_target)} · {rMultiple(f.tm.avg_R)}
                    </span>
                  </>
                ) : null}
              </>
            }
          />
        ))}
      </div>
    </Card>
  );
}
