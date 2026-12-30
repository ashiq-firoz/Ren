"use client";

import { useQueryClient } from "@tanstack/react-query";
import { AlertCircle, ArrowUp, CandlestickChart, MessageSquare } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent, type ReactNode } from "react";
import { IconButton } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { ErrorState, SkeletonText } from "@/components/ui/feedback";
import { Textarea } from "@/components/ui/input";
import { Markdown } from "@/components/ui/markdown";
import { formatDateTime, formatTime } from "@/lib/format";
import { qk } from "@/lib/query-keys";
import type { DtChatMessage } from "@/lib/types";
import { cn } from "@/lib/utils";
import { useDeskChat, useSendDeskChat } from "./use-daytrader";

const SUGGESTIONS = [
  "What's the plan for today?",
  "How close are we to today's target?",
  "Why did you take (or skip) the last trade?",
  "Explain the Time Machine verdicts on the focus list.",
];

function Avatar() {
  return (
    <span aria-hidden className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-full bg-brand text-brand-fg">
      <CandlestickChart className="size-3.5" />
    </span>
  );
}

function UserBubble({ content, sending, time }: { content: string; sending?: boolean; time?: string }) {
  return (
    <div className="flex flex-col items-end gap-1">
      <div
        className={cn(
          "max-w-[88%] rounded-2xl rounded-br-md bg-surface-2 px-3.5 py-2 text-[13.5px] leading-relaxed break-words whitespace-pre-wrap text-fg",
          sending && "opacity-70",
        )}
      >
        {content}
      </div>
      <span className="text-[11px] text-subtle">
        {sending ? "Sending…" : time ? <time dateTime={time} title={formatDateTime(time)}>{formatTime(time)}</time> : null}
      </span>
    </div>
  );
}

function AssistantBubble({ m }: { m: DtChatMessage }) {
  const pending = m.status === "pending";
  return (
    <div className="flex gap-2.5">
      <Avatar />
      <div className="min-w-0 flex-1">
        <div className="flex h-7 items-center gap-2">
          <span className="text-[12.5px] font-semibold text-fg">Day Trader</span>
          <time dateTime={m.created_at} title={formatDateTime(m.created_at)} className="text-[11px] text-subtle">
            {formatTime(m.created_at)}
          </time>
        </div>
        {m.content && <Markdown content={m.content} size="sm" streaming={pending} />}
        {pending && (
          <div className="flex min-w-0 items-center gap-2 text-xs text-muted" role="status">
            <div className="typing-dots flex h-5 shrink-0 items-center" aria-label="The Day Trader is replying">
              <span />
              <span />
              <span />
            </div>
            {m.step && <span className="truncate">{m.step}</span>}
          </div>
        )}
        {m.status === "failed" && (
          <p className="mt-1 inline-flex items-center gap-1.5 text-xs text-danger">
            <AlertCircle className="size-3.5" /> The Day Trader couldn&apos;t finish this reply.
          </p>
        )}
      </div>
    </div>
  );
}

/** The Day Trader agent's own chat (separate from Ren's conversations). */
export function DeskChat({ className, readOnly }: { className?: string; readOnly: boolean }) {
  const qc = useQueryClient();
  const chat = useDeskChat();
  const send = useSendDeskChat();
  const [text, setText] = useState("");
  const listRef = useRef<HTMLDivElement>(null);
  const stickToBottom = useRef(true);
  const wasPending = useRef(false);

  const messages = chat.data?.messages ?? [];
  const pending = messages.some((m) => m.status === "pending");
  const optimistic = send.isPending && typeof send.variables === "string" ? send.variables : null;
  const last = messages[messages.length - 1];

  // A finished reply may have changed the desk (settings, start / stop): refresh it.
  useEffect(() => {
    if (wasPending.current && !pending) void qc.invalidateQueries({ queryKey: qk.daytraderDesk });
    wasPending.current = pending;
  }, [pending, qc]);

  // Keep the newest message in view unless the reader scrolled up.
  const tailKey = `${messages.length}|${last?.id}|${last?.status}|${last?.step}|${last?.content?.length}|${optimistic ?? ""}`;
  useEffect(() => {
    const el = listRef.current;
    if (el && stickToBottom.current) el.scrollTop = el.scrollHeight;
  }, [tailKey]);

  const submit = (raw: string) => {
    const msg = raw.trim();
    if (!msg || send.isPending || readOnly) return;
    stickToBottom.current = true;
    setText("");
    send.mutate(msg, { onError: () => setText((t) => t || msg) });
  };

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    submit(text);
  };

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      submit(text);
    }
  };

  let body: ReactNode;
  if (chat.isLoading) {
    body = (
      <div className="space-y-5 p-4">
        <SkeletonText lines={2} />
        <SkeletonText lines={3} />
      </div>
    );
  } else if (chat.error && !chat.data) {
    body = <ErrorState compact error={chat.error} title="Couldn't load the chat" onRetry={() => void chat.refetch()} />;
  } else if (messages.length === 0 && !optimistic) {
    body = (
      <div className="flex flex-col items-center gap-3 px-5 py-10 text-center">
        <span className="flex size-10 items-center justify-center rounded-xl border border-border bg-surface-2 text-muted">
          <MessageSquare className="size-4" />
        </span>
        <div>
          <p className="font-serif-display text-xl text-fg">Ask the Day Trader</p>
          <p className="mt-1 text-[13px] text-muted">It runs this desk and can explain every scan, trade and number.</p>
        </div>
        <div className="flex flex-col items-stretch gap-1.5 self-stretch">
          {SUGGESTIONS.map((s) => (
            <button
              key={s}
              type="button"
              disabled={readOnly || send.isPending}
              onClick={() => submit(s)}
              className="rounded-lg border border-border px-3 py-2 text-left text-[12.5px] text-fg transition-colors hover:border-border-strong hover:bg-surface-2 disabled:opacity-50"
            >
              {s}
            </button>
          ))}
        </div>
      </div>
    );
  } else {
    body = (
      <div className="space-y-4 p-4">
        {messages.map((m) =>
          m.role === "user" ? <UserBubble key={m.id} content={m.content} time={m.created_at} /> : <AssistantBubble key={m.id} m={m} />,
        )}
        {optimistic && <UserBubble content={optimistic} sending />}
      </div>
    );
  }

  return (
    <Card className={cn("flex min-h-0 flex-col overflow-hidden", className)}>
      <CardHeader
        icon={<CandlestickChart />}
        title="Chat with the Day Trader"
        description="The agent that runs this desk — separate from Ren. Everything here is a simulation."
      />
      <div
        ref={listRef}
        onScroll={(e) => {
          const el = e.currentTarget;
          stickToBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
        }}
        className="min-h-0 flex-1 overflow-y-auto"
        aria-live="polite"
      >
        {body}
      </div>
      <form onSubmit={onSubmit} className="border-t border-border p-3">
        <div className="flex items-end gap-2">
          <Textarea
            autosize
            minRows={1}
            maxRows={6}
            value={text}
            disabled={readOnly}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={onKeyDown}
            placeholder={readOnly ? "Viewers can't message the Day Trader" : "Message the Day Trader…"}
            aria-label="Message the Day Trader"
            className="text-[13.5px]"
          />
          <IconButton
            type="submit"
            label="Send"
            icon={<ArrowUp />}
            variant="primary"
            size="md"
            className="mb-0.5 size-9"
            loading={send.isPending}
            disabled={readOnly || !text.trim()}
          />
        </div>
        <p className="mt-1.5 px-0.5 text-[11px] text-subtle">Enter to send · Shift+Enter for a new line</p>
      </form>
    </Card>
  );
}
