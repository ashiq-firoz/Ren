"use client";

import { ImageOff, RefreshCw } from "lucide-react";
import Link from "next/link";
import { useEffect, useState, type ReactNode } from "react";
import { useFileClick } from "@/components/files/file-viewer-context";
import { Skeleton } from "@/components/ui/feedback";
import { rawFetch } from "@/lib/api";
import { viewerHref } from "@/lib/files";
import { cn } from "@/lib/utils";

/**
 * A workspace PNG as an object URL. Downloads need the bearer header, so the bytes are fetched like the file viewer
 * does and the URL is revoked on unmount / change. `version` re-fetches a chart rewritten at the same path.
 */
export function useWorkspaceImage(path: string | null, version: string | number = "") {
  const [attempt, setAttempt] = useState(0);
  const key = path ? `${path}|${version}|${attempt}` : null;
  const [state, setState] = useState<{ key: string; url: string | null; error: unknown } | null>(null);

  useEffect(() => {
    if (!path) return;
    const k = `${path}|${version}|${attempt}`;
    const ctrl = new AbortController();
    let url: string | null = null;
    rawFetch("GET", "/files/download", { query: { path }, signal: ctrl.signal })
      .then((res) => res.blob())
      .then((blob) => {
        if (ctrl.signal.aborted) return;
        // Force an image type so the browser never sniffs the bytes as something else.
        url = URL.createObjectURL(blob.type.startsWith("image/") ? blob : new Blob([blob], { type: "image/png" }));
        setState({ key: k, url, error: null });
      })
      .catch((error: unknown) => {
        if (!ctrl.signal.aborted) setState({ key: k, url: null, error });
      });
    return () => {
      ctrl.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [path, version, attempt]);

  const current = state && state.key === key ? state : null;
  return {
    url: current?.url ?? null,
    error: current?.error ?? null,
    loading: !!key && !current,
    retry: () => setAttempt((n) => n + 1),
  };
}

/** A chart PNG in a framed figure; a plain click opens it in the side file viewer. */
export function ChartFigure({
  path,
  alt,
  caption,
  version,
  className,
}: {
  path: string;
  alt: string;
  caption?: ReactNode;
  version?: string | number;
  className?: string;
}) {
  const img = useWorkspaceImage(path, version);
  const fileClick = useFileClick();
  return (
    <figure className={cn("flex min-w-0 flex-col overflow-hidden rounded-card border border-border bg-surface", className)}>
      <div className="relative aspect-[16/10] w-full bg-surface-2">
        {img.url ? (
          <Link
            href={viewerHref({ path })}
            prefetch={false}
            onClick={fileClick({ path })}
            title={`Open ${alt}`}
            className="block size-full"
          >
            {/* Object URL of an authenticated download — next/image can't optimise it. */}
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src={img.url} alt={alt} className="size-full object-contain" />
          </Link>
        ) : img.error ? (
          <div className="flex size-full flex-col items-center justify-center gap-2 p-4 text-center text-xs text-muted">
            <ImageOff className="size-5 text-subtle" aria-hidden />
            <span>Couldn&apos;t load this chart</span>
            <button
              type="button"
              onClick={img.retry}
              className="inline-flex items-center gap-1 font-medium text-fg underline underline-offset-2"
            >
              <RefreshCw className="size-3" /> Retry
            </button>
          </div>
        ) : (
          <Skeleton className="absolute inset-0 h-full rounded-none" />
        )}
      </div>
      {caption && <figcaption className="flex min-w-0 items-center gap-2 border-t border-border px-3 py-2 text-[12.5px]">{caption}</figcaption>}
    </figure>
  );
}
