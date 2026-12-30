"use client";

import { FilePen, FileText } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { FileLink } from "@/components/files/file-link";
import { useFileClick, useOptionalFileViewer } from "@/components/files/file-viewer-context";
import { Button, buttonClass } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/feedback";
import { Markdown } from "@/components/ui/markdown";
import { Dialog } from "@/components/ui/overlay";
import { fileNameOf, viewerHref } from "@/lib/files";
import { toast } from "@/lib/toast";
import type { DtDesk, DtReport } from "@/lib/types";
import { cn } from "@/lib/utils";
import { longDate, pct, pnlClass, signedInr } from "./format";
import { useWriteReport } from "./use-daytrader";

/** `markdown` is documented as a workspace path; tolerate inline Markdown too. */
function isPath(markdown: string): boolean {
  const s = markdown.trim();
  return !!s && !s.includes("\n") && /\.(md|markdown)$/i.test(s);
}

function OpenReport({ report, onInline }: { report: DtReport; onInline: (r: DtReport) => void }) {
  const fileClick = useFileClick();
  if (!report.markdown) return null;
  if (!isPath(report.markdown)) {
    return (
      <Button size="xs" variant="secondary" icon={<FileText className="size-3" />} onClick={() => onInline(report)}>
        Open
      </Button>
    );
  }
  const source = { path: report.markdown.trim() };
  return (
    <Link
      href={viewerHref(source)}
      prefetch={false}
      onClick={fileClick(source)}
      aria-label={`Open the report for ${report.date}`}
      className={buttonClass("secondary", "xs")}
    >
      <FileText className="size-3" />
      Open
    </Link>
  );
}

export function ReportsList({ desk, readOnly }: { desk: DtDesk; readOnly: boolean }) {
  const reports = desk.reports ?? [];
  const write = useWriteReport();
  const viewer = useOptionalFileViewer();
  const [inline, setInline] = useState<DtReport | null>(null);

  const openReport = (r: DtReport) => {
    if (isPath(r.markdown) && viewer) viewer.openFile({ path: r.markdown.trim() });
    else setInline(r);
  };

  const onWrite = () =>
    write.mutate(undefined, {
      onSuccess: (res) => {
        const report = res?.report;
        toast.success("Today's report is ready", {
          description: report ? `${longDate(report.date)} · ${signedInr(report.pnl)}` : undefined,
          action: report?.markdown ? { label: "Open report", onClick: () => openReport(report) } : undefined,
        });
      },
    });

  return (
    <Card className="overflow-hidden">
      <CardHeader
        icon={<FileText />}
        title="Daily reports"
        description={`Written at ${desk.settings?.report_at ?? "17:30"} IST each trading day, with charts`}
        actions={
          <Button size="sm" variant="secondary" icon={<FilePen className="size-3.5" />} loading={write.isPending} disabled={readOnly} onClick={onWrite}>
            Write today&apos;s report now
          </Button>
        }
      />
      {reports.length === 0 ? (
        <EmptyState compact icon={<FileText />} title="No reports yet" description="The first report is written after the first trading day's close." />
      ) : (
        <ul className="max-h-[460px] divide-y divide-border overflow-y-auto">
          {reports.map((r) => (
            <li key={r.date} className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3">
              <div className="min-w-0 flex-1">
                <p className="text-[13.5px] font-medium text-fg">{longDate(r.date)}</p>
                <p className="mt-0.5 text-xs text-muted tabular-nums">
                  {r.trades} trade{r.trades === 1 ? "" : "s"}
                  {r.charts?.length ? ` · ${r.charts.length} chart${r.charts.length === 1 ? "" : "s"}` : ""}
                </p>
                {r.charts?.length > 0 && (
                  <div className="mt-1.5 flex flex-wrap gap-1.5 text-xs">
                    {r.charts.map((c) => (
                      <FileLink key={c} path={c} mono={false}>
                        {fileNameOf(c)}
                      </FileLink>
                    ))}
                  </div>
                )}
              </div>
              <div className="text-right tabular-nums">
                <p className={cn("text-[13.5px] font-semibold", pnlClass(r.pnl))}>{signedInr(r.pnl)}</p>
                <p className={cn("text-xs", pnlClass(r.pnl_pct))}>{pct(r.pnl_pct, { signed: true })}</p>
              </div>
              <OpenReport report={r} onInline={setInline} />
            </li>
          ))}
        </ul>
      )}
      <Dialog
        open={!!inline}
        onOpenChange={(o) => !o && setInline(null)}
        title={inline ? `Report · ${longDate(inline.date)}` : undefined}
        size="lg"
      >
        {inline && <Markdown content={inline.markdown} size="sm" />}
      </Dialog>
    </Card>
  );
}
