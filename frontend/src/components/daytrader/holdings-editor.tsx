"use client";

import { Briefcase, Pencil, Plus, ShieldCheck, Trash2 } from "lucide-react";
import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button, IconButton } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Table, TableContainer, TBody, TD, TH, THead, TR } from "@/components/ui/table";
import { toast } from "@/lib/toast";
import type { DtDesk, DtHoldingInput } from "@/lib/types";
import { uid } from "@/lib/utils";
import { inr, normalizeTickers, price, qty } from "./format";
import { useSaveHoldings } from "./use-daytrader";

interface Row {
  key: string;
  symbol: string;
  quantity: string;
  average_price: string;
}

const blankRow = (): Row => ({ key: uid("h-"), symbol: "", quantity: "", average_price: "" });

function rowError(r: Row): string | null {
  const empty = !r.symbol.trim() && !r.quantity.trim() && !r.average_price.trim();
  if (empty) return null;
  if (!r.symbol.trim()) return "Add a symbol";
  const q = Number(r.quantity);
  if (!r.quantity.trim() || !Number.isFinite(q) || q <= 0 || !Number.isInteger(q)) return "Quantity must be a whole number above 0";
  if (r.average_price.trim()) {
    const p = Number(r.average_price.replace(/,/g, ""));
    if (!Number.isFinite(p) || p <= 0) return "Average price must be above 0";
  }
  return null;
}

export function HoldingsEditor({ desk, readOnly }: { desk: DtDesk; readOnly: boolean }) {
  const holdings = desk.holdings ?? [];
  const protectOn = desk.settings?.protect_holdings;
  const save = useSaveHoldings();
  // null = viewing; rows = editing a local copy (polling never overwrites what you type).
  const [rows, setRows] = useState<Row[] | null>(null);

  const startEdit = () =>
    setRows(
      holdings.length
        ? holdings.map((h) => ({
            key: uid("h-"),
            symbol: h.symbol,
            quantity: String(h.quantity),
            average_price: h.average_price === null || h.average_price === undefined ? "" : String(h.average_price),
          }))
        : [blankRow()],
    );

  const update = (key: string, patch: Partial<Row>) => setRows((rs) => rs && rs.map((r) => (r.key === key ? { ...r, ...patch } : r)));

  const onSave = () => {
    if (!rows) return;
    const errs = rows.map(rowError).filter(Boolean);
    if (errs.length) {
      toast.error("Check the holdings", { description: errs[0] ?? undefined });
      return;
    }
    const payload: DtHoldingInput[] = rows
      .filter((r) => r.symbol.trim())
      .map((r) => {
        const avg = r.average_price.trim() ? Number(r.average_price.replace(/,/g, "")) : undefined;
        return {
          symbol: normalizeTickers(r.symbol)[0] ?? r.symbol.trim().toUpperCase(),
          quantity: Number(r.quantity),
          ...(avg !== undefined ? { average_price: avg } : {}),
        };
      });
    save.mutate(payload, { onSuccess: () => setRows(null) });
  };

  return (
    <Card className="overflow-hidden">
      <CardHeader
        icon={<Briefcase />}
        title="Long-term holdings"
        description={
          protectOn
            ? "Protected: the desk never sells stocks you already hold — it only trades what it bought today."
            : "Protection is off in settings, so the engine may sell these."
        }
        actions={
          rows ? null : (
            <Button size="xs" icon={<Pencil className="size-3" />} disabled={readOnly} onClick={startEdit}>
              Edit
            </Button>
          )
        }
      />
      {rows ? (
        <div className="space-y-3 p-4">
          <div className="hidden grid-cols-[minmax(0,1.4fr)_minmax(0,0.8fr)_minmax(0,1fr)_32px] gap-2 text-[11px] font-medium tracking-wide text-subtle uppercase sm:grid">
            <span>Symbol</span>
            <span>Quantity</span>
            <span>Average price (₹, optional)</span>
            <span />
          </div>
          {rows.map((r) => {
            const err = rowError(r);
            return (
              <div key={r.key} className="space-y-1">
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-[minmax(0,1.4fr)_minmax(0,0.8fr)_minmax(0,1fr)_32px]">
                  <Input
                    inputSize="sm"
                    aria-label="Symbol"
                    placeholder="RELIANCE.NS"
                    value={r.symbol}
                    className="col-span-2 uppercase sm:col-span-1"
                    onChange={(e) => update(r.key, { symbol: e.target.value })}
                  />
                  <Input
                    inputSize="sm"
                    aria-label="Quantity"
                    inputMode="numeric"
                    placeholder="Qty"
                    value={r.quantity}
                    onChange={(e) => update(r.key, { quantity: e.target.value })}
                  />
                  <div className="flex items-center gap-1 sm:contents">
                    <Input
                      inputSize="sm"
                      aria-label="Average price"
                      inputMode="decimal"
                      placeholder="Avg price"
                      value={r.average_price}
                      onChange={(e) => update(r.key, { average_price: e.target.value })}
                    />
                    <IconButton
                      label={`Remove ${r.symbol || "row"}`}
                      icon={<Trash2 />}
                      variant="danger"
                      size="md"
                      onClick={() => setRows((rs) => rs && rs.filter((x) => x.key !== r.key))}
                    />
                  </div>
                </div>
                {err && <p className="text-xs text-danger">{err}</p>}
              </div>
            );
          })}
          <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
            <Button size="sm" variant="ghost" icon={<Plus className="size-3.5" />} onClick={() => setRows((rs) => [...(rs ?? []), blankRow()])}>
              Add holding
            </Button>
            <div className="flex items-center gap-2">
              <Button size="sm" variant="ghost" disabled={save.isPending} onClick={() => setRows(null)}>
                Cancel
              </Button>
              <Button size="sm" variant="primary" loading={save.isPending} onClick={onSave}>
                Save holdings
              </Button>
            </div>
          </div>
          <p className="text-xs text-muted">Saving replaces the whole list. Bare NSE symbols get “.NS”.</p>
        </div>
      ) : holdings.length === 0 ? (
        <EmptyState
          compact
          icon={<ShieldCheck />}
          title="No holdings"
          description="Add stocks you hold long-term so the desk knows not to sell them."
        />
      ) : (
        <TableContainer>
          <Table>
            <THead>
              <TR>
                <TH>Symbol</TH>
                <TH className="text-right">Qty</TH>
                <TH className="text-right">Avg price</TH>
                <TH className="text-right">Last</TH>
                <TH className="text-right">Value</TH>
                <TH />
              </TR>
            </THead>
            <TBody>
              {holdings.map((h) => (
                <TR key={h.symbol}>
                  <TD className="font-medium text-fg">{h.symbol}</TD>
                  <TD className="text-right tabular-nums">{qty(h.quantity)}</TD>
                  <TD className="text-right tabular-nums">{price(h.average_price)}</TD>
                  <TD className="text-right tabular-nums">{price(h.last_price)}</TD>
                  <TD className="text-right tabular-nums">{inr(h.value)}</TD>
                  <TD className="text-right">
                    {h.protected ? (
                      <Badge tone="success" icon={<ShieldCheck />}>
                        Protected
                      </Badge>
                    ) : (
                      <Badge tone="neutral">Unprotected</Badge>
                    )}
                  </TD>
                </TR>
              ))}
            </TBody>
          </Table>
        </TableContainer>
      )}
    </Card>
  );
}
