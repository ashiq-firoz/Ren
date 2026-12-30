"use client";

import { ArrowDownRight, ArrowUpRight, Layers, ListOrdered } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Card, CardHeader } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/feedback";
import { Table, TableContainer, TBody, TD, TH, THead, TR } from "@/components/ui/table";
import type { DtDesk, DtSide } from "@/lib/types";
import { cn } from "@/lib/utils";
import { EXIT_REASON, inr, istTime, pct, pnlClass, price, qty, rMultiple, shortSymbol, signedInr } from "./format";

function SideBadge({ side }: { side: DtSide }) {
  return side === "short" ? (
    <Badge tone="warning" size="xs" icon={<ArrowDownRight />}>
      Short
    </Badge>
  ) : (
    <Badge tone="info" size="xs" icon={<ArrowUpRight />}>
      Long
    </Badge>
  );
}

function SymbolCell({ symbol, name }: { symbol: string; name?: string | null }) {
  return (
    <div className="min-w-0">
      <p className="font-medium whitespace-nowrap text-fg" title={symbol}>
        {shortSymbol(symbol)}
      </p>
      {name && <p className="max-w-[180px] truncate text-[11.5px] text-muted">{name}</p>}
    </div>
  );
}

export function PositionsTable({ desk }: { desk: DtDesk }) {
  const positions = desk.positions ?? [];
  const total = positions.reduce((sum, p) => sum + (p.unrealized_pnl ?? 0), 0);
  return (
    <Card className="overflow-hidden">
      <CardHeader
        icon={<Layers />}
        title="Open positions"
        description={
          positions.length
            ? `${positions.length} simulated intraday position${positions.length === 1 ? "" : "s"}, marked to the live price`
            : "Simulated intraday positions, marked to the live price"
        }
        actions={
          positions.length > 0 ? (
            <span className={cn("text-[13px] font-semibold tabular-nums", pnlClass(total))}>{signedInr(total)}</span>
          ) : undefined
        }
      />
      {positions.length === 0 ? (
        <EmptyState compact icon={<Layers />} title="No open positions" description="Positions appear here when a breakout is bought." />
      ) : (
        <TableContainer>
          <Table>
            <THead>
              <TR>
                <TH>Symbol</TH>
                <TH>Side</TH>
                <TH className="text-right">Qty</TH>
                <TH className="text-right">Entry</TH>
                <TH className="text-right">Last</TH>
                <TH className="text-right">Stop</TH>
                <TH className="text-right">Target</TH>
                <TH className="text-right">Value</TH>
                <TH className="text-right">Unrealized</TH>
                <TH className="text-right">Since (IST)</TH>
              </TR>
            </THead>
            <TBody>
              {positions.map((p) => (
                <TR key={p.trade_id || p.symbol}>
                  <TD>
                    <SymbolCell symbol={p.symbol} name={p.name} />
                  </TD>
                  <TD>
                    <SideBadge side={p.side} />
                  </TD>
                  <TD className="text-right tabular-nums">{qty(p.quantity)}</TD>
                  <TD className="text-right tabular-nums">{price(p.entry_price)}</TD>
                  <TD className="text-right tabular-nums" title={p.last_time ? `As of ${istTime(p.last_time, true)} IST` : undefined}>
                    {price(p.last_price)}
                  </TD>
                  <TD className="text-right text-danger tabular-nums">{price(p.stop)}</TD>
                  <TD className="text-right text-success tabular-nums">{price(p.target)}</TD>
                  <TD className="text-right tabular-nums">{inr(p.value, 0)}</TD>
                  <TD className={cn("text-right whitespace-nowrap tabular-nums", pnlClass(p.unrealized_pnl))}>
                    {signedInr(p.unrealized_pnl)}
                    <span className="block text-[11.5px]">{pct(p.unrealized_pct, { signed: true })}</span>
                  </TD>
                  <TD className="text-right text-muted tabular-nums">{istTime(p.entry_time)}</TD>
                </TR>
              ))}
            </TBody>
          </Table>
        </TableContainer>
      )}
    </Card>
  );
}

export function TradesTable({ desk }: { desk: DtDesk }) {
  const trades = desk.trades ?? [];
  const closed = trades.filter((t) => t.status === "closed");
  const realized = closed.reduce((sum, t) => sum + (t.pnl ?? 0), 0);
  return (
    <Card className="overflow-hidden">
      <CardHeader
        icon={<ListOrdered />}
        title="Today's trades"
        description={trades.length ? `${trades.length} trade${trades.length === 1 ? "" : "s"}, newest first · prices in ₹` : "Every simulated fill today"}
        actions={
          closed.length > 0 ? (
            <span className={cn("text-[13px] font-semibold tabular-nums", pnlClass(realized))} title="Realized P&L of closed trades">
              {signedInr(realized)}
            </span>
          ) : undefined
        }
      />
      {trades.length === 0 ? (
        <EmptyState
          compact
          icon={<ListOrdered />}
          title="No trades yet today"
          description="The engine buys only when an opening-range breakout passes the Time Machine and the risk checks."
        />
      ) : (
        <TableContainer>
          <Table>
            <THead>
              <TR>
                <TH>Time (IST)</TH>
                <TH>Symbol</TH>
                <TH className="text-right">Qty</TH>
                <TH className="text-right">Entry</TH>
                <TH className="text-right">Exit</TH>
                <TH>Reason</TH>
                <TH className="text-right">P&amp;L</TH>
                <TH className="text-right">R</TH>
                <TH className="text-right">Charges</TH>
              </TR>
            </THead>
            <TBody>
              {trades.map((t) => {
                const reason = t.exit_reason ? EXIT_REASON[t.exit_reason] : null;
                return (
                  <TR key={t.id}>
                    <TD className="whitespace-nowrap text-muted tabular-nums">
                      {istTime(t.entry_time)}
                      {t.exit_time && <> → {istTime(t.exit_time)}</>}
                    </TD>
                    <TD>
                      <div className="flex items-center gap-2">
                        <SymbolCell symbol={t.symbol} />
                        <SideBadge side={t.side} />
                      </div>
                      {t.tm_verdict && (
                        <p className="mt-0.5 max-w-[220px] truncate text-[11.5px] text-muted" title={t.tm_verdict}>
                          TM: {t.tm_verdict}
                        </p>
                      )}
                    </TD>
                    <TD className="text-right tabular-nums">{qty(t.quantity)}</TD>
                    <TD className="text-right tabular-nums">
                      {price(t.entry_price)}
                      <span className="block text-[11px] text-subtle" title="Stop / target">
                        {price(t.stop)} / {price(t.target)}
                      </span>
                    </TD>
                    <TD className="text-right tabular-nums">{t.exit_price === null ? "—" : price(t.exit_price)}</TD>
                    <TD>
                      {t.status === "open" ? (
                        <Badge tone="info" size="xs" dot pulse>
                          Open
                        </Badge>
                      ) : reason ? (
                        <Badge tone={reason.tone} size="xs">
                          {reason.label}
                        </Badge>
                      ) : (
                        <span className="text-muted">{t.exit_reason ?? "—"}</span>
                      )}
                    </TD>
                    <TD className={cn("text-right font-medium whitespace-nowrap tabular-nums", pnlClass(t.pnl))}>{signedInr(t.pnl)}</TD>
                    <TD className={cn("text-right tabular-nums", pnlClass(t.r_multiple))}>{rMultiple(t.r_multiple, 1)}</TD>
                    <TD className="text-right text-muted tabular-nums">{inr(t.charges)}</TD>
                  </TR>
                );
              })}
            </TBody>
          </Table>
        </TableContainer>
      )}
    </Card>
  );
}
