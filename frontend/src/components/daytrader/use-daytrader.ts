"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { qk } from "@/lib/query-keys";
import { toast } from "@/lib/toast";
import type { DtChatResponse, DtDesk, DtHoldingInput, DtReportResponse, DtSettings } from "@/lib/types";
import { inr } from "./format";

/* ---------------- Desk ---------------- */

/** The desk: every 15 s while the engine runs, every 60 s otherwise. */
export function useDesk() {
  return useQuery({
    queryKey: qk.daytraderDesk,
    queryFn: () => api.get<DtDesk>("/daytrader/desk"),
    refetchInterval: (query) => (query.state.data?.running ? 15_000 : 60_000),
    staleTime: 10_000,
  });
}

/** Write a desk returned by a mutation into the cache, then refetch to reconcile. */
function useDeskSync() {
  const qc = useQueryClient();
  return {
    set: (desk: DtDesk | undefined) => {
      if (desk && typeof desk === "object") qc.setQueryData(qk.daytraderDesk, desk);
    },
    refetch: () => void qc.invalidateQueries({ queryKey: qk.daytraderDesk }),
  };
}

export function useFundDesk() {
  const sync = useDeskSync();
  return useMutation({
    mutationFn: (amount: number) => api.post<DtDesk>("/daytrader/desk/fund", { amount }),
    onSuccess: (desk, amount) => {
      sync.set(desk);
      toast.success("Simulation wallet funded", { description: `${inr(amount, 0)} of simulated money is ready to trade.` });
    },
    onSettled: sync.refetch,
    meta: { errorTitle: "Couldn't fund the wallet" },
  });
}

export function useUpdateDeskSettings() {
  const sync = useDeskSync();
  return useMutation({
    mutationFn: (patch: Partial<DtSettings>) => api.patch<DtDesk>("/daytrader/desk/settings", patch),
    onSuccess: (desk) => {
      sync.set(desk);
      toast.success("Settings saved");
    },
    onSettled: sync.refetch,
    meta: { errorTitle: "Couldn't save the settings" },
  });
}

export function useSaveHoldings() {
  const sync = useDeskSync();
  return useMutation({
    mutationFn: (holdings: DtHoldingInput[]) => api.post<DtDesk>("/daytrader/desk/holdings", { holdings }),
    onSuccess: (desk) => {
      sync.set(desk);
      toast.success("Holdings saved");
    },
    onSettled: sync.refetch,
    meta: { errorTitle: "Couldn't save the holdings" },
  });
}

export function useStartDesk() {
  const sync = useDeskSync();
  return useMutation({
    mutationFn: () => api.post<DtDesk>("/daytrader/desk/start"),
    onSuccess: (desk) => {
      sync.set(desk);
      toast.success("Day Trader started", {
        description: desk?.today?.status_line || "The engine trades from 09:30 to the flat-by time each NSE trading day.",
      });
    },
    onSettled: sync.refetch,
    meta: { errorTitle: "Couldn't start the Day Trader" },
  });
}

export function useStopDesk() {
  const sync = useDeskSync();
  return useMutation({
    mutationFn: (squareOff: boolean) => api.post<DtDesk>("/daytrader/desk/stop", { square_off: squareOff }),
    onSuccess: (desk) => {
      sync.set(desk);
      toast.success("Day Trader stopped", { description: "No new trades will be taken." });
    },
    onSettled: sync.refetch,
    meta: { errorTitle: "Couldn't stop the Day Trader" },
  });
}

/** Runs the morning analysis now (can take about a minute). */
export function useScanDesk() {
  const sync = useDeskSync();
  return useMutation({
    mutationFn: () => api.post<DtDesk>("/daytrader/desk/scan"),
    onSuccess: (desk) => {
      sync.set(desk);
      const n = desk?.focus?.length ?? 0;
      toast.success("Analysis finished", {
        description: n ? `${n} stock${n === 1 ? "" : "s"} to focus on.` : "No stocks made the focus list.",
      });
    },
    onSettled: sync.refetch,
    meta: { errorTitle: "Analysis failed" },
  });
}

/** Writes today's report now; the caller decides what to do with the report (e.g. open it). */
export function useWriteReport() {
  const sync = useDeskSync();
  return useMutation({
    mutationFn: () => api.post<DtReportResponse>("/daytrader/desk/report"),
    onSuccess: (res) => sync.set(res?.desk),
    onSettled: sync.refetch,
    meta: { errorTitle: "Couldn't write the report" },
  });
}

/* ---------------- Chat (the Day Trader agent, not Ren) ---------------- */

/** Every 2 s while a reply is pending, every 20 s otherwise. */
export function useDeskChat() {
  return useQuery({
    queryKey: qk.daytraderChat,
    queryFn: () => api.get<DtChatResponse>("/daytrader/chat"),
    refetchInterval: (query) => (query.state.data?.messages?.some((m) => m.status === "pending") ? 2_000 : 20_000),
    staleTime: 1_000,
  });
}

export function useSendDeskChat() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (message: string) => api.post<DtChatResponse>("/daytrader/chat", { message }),
    onSuccess: (res) => {
      if (res && Array.isArray(res.messages)) qc.setQueryData(qk.daytraderChat, res);
    },
    onSettled: () => void qc.invalidateQueries({ queryKey: qk.daytraderChat }),
    meta: { errorTitle: "Couldn't message the Day Trader" },
  });
}
