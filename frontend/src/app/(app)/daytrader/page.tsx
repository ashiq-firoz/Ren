"use client";

import { CandlestickChart, MessageSquare, RefreshCw, WifiOff } from "lucide-react";
import { useState, type ReactNode } from "react";
import { ActivityLog } from "@/components/daytrader/activity-log";
import { DeskChat } from "@/components/daytrader/desk-chat";
import { DeskHeader } from "@/components/daytrader/desk-header";
import { EquityCurve } from "@/components/daytrader/equity-curve";
import { FocusPanel, TimeMachineCharts } from "@/components/daytrader/focus-panel";
import { FundWalletHero } from "@/components/daytrader/fund-wallet";
import { HoldingsEditor } from "@/components/daytrader/holdings-editor";
import { ReportsList } from "@/components/daytrader/reports-list";
import { SettingsPanel } from "@/components/daytrader/settings-panel";
import { PositionsTable, TradesTable } from "@/components/daytrader/trade-tables";
import { useDesk } from "@/components/daytrader/use-daytrader";
import { WalletCards } from "@/components/daytrader/wallet-cards";
import { PageContainer } from "@/components/shell/page-header";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { ErrorState, Notice, Skeleton } from "@/components/ui/feedback";
import { Tabs } from "@/components/ui/tabs";
import { errorMessage } from "@/lib/api";
import { formatTimeWithSeconds } from "@/lib/format";
import type { DtDesk } from "@/lib/types";
import { cn } from "@/lib/utils";
import { useRole } from "@/providers/auth";

type Tab = "desk" | "chat";

function DeskSkeleton() {
  return (
    <div className="space-y-5" aria-hidden>
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-3">
        {Array.from({ length: 3 }).map((_, i) => (
          <Skeleton key={i} className="h-[104px] rounded-card" />
        ))}
        <Skeleton className="col-span-2 h-[150px] rounded-card" />
        <Skeleton className="col-span-2 h-[150px] rounded-card lg:col-span-1" />
      </div>
      <Skeleton className="h-14 w-full rounded-card" />
      <Skeleton className="h-60 w-full rounded-card" />
    </div>
  );
}

function DeskSections({ desk, readOnly }: { desk: DtDesk; readOnly: boolean }) {
  if (!desk.exists) {
    return (
      <>
        <FundWalletHero settings={desk.settings} readOnly={readOnly} />
        {desk.settings && <SettingsPanel desk={desk} readOnly={readOnly} />}
        <HoldingsEditor desk={desk} readOnly={readOnly} />
      </>
    );
  }
  return (
    <>
      <WalletCards desk={desk} />
      <SettingsPanel desk={desk} readOnly={readOnly} />
      <EquityCurve desk={desk} />
      <PositionsTable desk={desk} />
      <TradesTable desk={desk} />
      <FocusPanel desk={desk} readOnly={readOnly} />
      <TimeMachineCharts desk={desk} />
      <ActivityLog desk={desk} />
      <ReportsList desk={desk} readOnly={readOnly} />
      <HoldingsEditor desk={desk} readOnly={readOnly} />
    </>
  );
}

export default function DayTraderPage() {
  const desk = useDesk();
  const { canWrite } = useRole();
  const readOnly = !canWrite;
  const [tab, setTab] = useState<Tab>("desk");
  const data = desk.data;

  let main: ReactNode;
  if (desk.isLoading) main = <DeskSkeleton />;
  else if (!data)
    main = (
      <Card>
        <ErrorState error={desk.error} title="Couldn't open the Day Trader desk" onRetry={() => void desk.refetch()} />
      </Card>
    );
  else main = <DeskSections desk={data} readOnly={readOnly} />;

  return (
    <PageContainer wide>
      <DeskHeader desk={data} readOnly={readOnly} />

      <Tabs<Tab>
        aria-label="Day Trader"
        idPrefix="daytrader-tab"
        value={tab}
        onValueChange={setTab}
        className="mb-5 xl:hidden"
        items={[
          { value: "desk", label: "Desk", icon: <CandlestickChart /> },
          { value: "chat", label: "Chat", icon: <MessageSquare /> },
        ]}
      />

      <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,1fr)_400px]">
        <div className={cn("min-w-0 space-y-5", tab !== "desk" && "max-xl:hidden")}>
          {data && desk.error && (
            <Notice
              tone="warning"
              icon={<WifiOff />}
              title="Couldn't refresh the desk"
              action={
                <Button size="xs" variant="secondary" icon={<RefreshCw className="size-3" />} loading={desk.isFetching} onClick={() => void desk.refetch()}>
                  Retry
                </Button>
              }
            >
              Showing the last update. {errorMessage(desk.error)}
            </Notice>
          )}

          {main}

          {data && (
            <footer className="space-y-1 border-t border-border pt-4 text-[11.5px] leading-relaxed text-subtle">
              {data.disclaimer && <p>{data.disclaimer}</p>}
              {desk.dataUpdatedAt > 0 && (
                <p className="tabular-nums">
                  Updated {formatTimeWithSeconds(new Date(desk.dataUpdatedAt).toISOString())} · refreshes every{" "}
                  {data.running ? "15 seconds while running" : "minute while stopped"}
                </p>
              )}
            </footer>
          )}
        </div>

        <aside className={cn("min-w-0 xl:sticky xl:top-6", tab !== "chat" && "max-xl:hidden")}>
          <DeskChat readOnly={readOnly} className="h-[calc(100dvh-15rem)] min-h-[440px] xl:h-[calc(100dvh-3rem)] xl:min-h-[520px]" />
        </aside>
      </div>
    </PageContainer>
  );
}
