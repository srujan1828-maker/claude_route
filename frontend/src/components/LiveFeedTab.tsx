"use client";

import React, { useEffect, useRef, useState } from "react";
import { Pause, Play, Radio, Trash2 } from "lucide-react";
import { BridgeApiError, fetchStatus } from "@/lib/api";
import type { BridgeEvent } from "@/lib/types";

interface LiveFeedTabProps {
  onBackendOffline?: () => void;
  onError?: (err: unknown) => void;
}

const MAX_EVENTS = 250;

function getEventBadgeStyle(type: string): string {
  if (type.includes("failed") || type.includes("error")) {
    return "bg-rose-100 text-rose-800 border-rose-200 dark:bg-rose-950/70 dark:text-rose-200 dark:border-rose-800";
  }
  if (type.includes("finished") || type.includes("sync_ok") || type.includes("resumed")) {
    return "bg-emerald-100 text-emerald-800 border-emerald-200 dark:bg-emerald-950/70 dark:text-emerald-200 dark:border-emerald-800";
  }
  if (type.includes("paused") || type.includes("cancelled")) {
    return "bg-amber-100 text-amber-800 border-amber-200 dark:bg-amber-950/70 dark:text-amber-200 dark:border-amber-800";
  }
  if (type.includes("state_changed")) {
    return "bg-violet-100 text-violet-800 border-violet-200 dark:bg-violet-950/70 dark:text-violet-200 dark:border-violet-800";
  }
  return "bg-sky-100 text-sky-800 border-sky-200 dark:bg-sky-950/70 dark:text-sky-200 dark:border-sky-800";
}

export function LiveFeedTab({ onBackendOffline, onError }: LiveFeedTabProps) {
  const [events, setEvents] = useState<BridgeEvent[]>([]);
  const [paused, setPaused] = useState(false);
  const [autoScroll, setAutoScroll] = useState(true);
  const [connected, setConnected] = useState<"connecting" | "open" | "error">(
    "connecting"
  );
  const listRef = useRef<HTMLDivElement | null>(null);
  const pausedRef = useRef(paused);
  pausedRef.current = paused;

  useEffect(() => {
    const es = new EventSource("/api/bridge/events");
    let disposed = false;
    setConnected("connecting");

    const pushEvent = (raw: string) => {
      if (pausedRef.current) return;
      try {
        const parsed = JSON.parse(raw) as BridgeEvent;
        if (!parsed || !parsed.type) return;
        setEvents((prev) => {
          if (parsed.id && prev.some((e) => e.id === parsed.id)) {
            return prev;
          }
          const next = [...prev, parsed];
          return next.length > MAX_EVENTS ? next.slice(-MAX_EVENTS) : next;
        });
      } catch {
        // Ignore non-JSON keepalive comments
      }
    };

    es.onopen = () => {
      setConnected("open");
    };

    es.addEventListener("bridge_event", (ev) => {
      if (ev instanceof MessageEvent && typeof ev.data === "string") {
        pushEvent(ev.data);
      }
    });

    es.onmessage = (ev) => {
      if (typeof ev.data === "string") {
        pushEvent(ev.data);
      }
    };

    es.onerror = () => {
      setConnected("error");
      // Probe /api/bridge/status before triggering global offline banner
      // so transient SSE reconnects do not falsely report Backend offline.
      void fetchStatus()
        .then(() => {
          // Backend is reachable; EventSource will reconnect automatically
        })
        .catch((err) => {
          if (disposed) return;
          if (err instanceof BridgeApiError && err.unauthorized) {
            onError?.(err);
            return;
          }
          if (
            err instanceof BridgeApiError &&
            (err.offline || err.status === 502)
          ) {
            onBackendOffline?.();
          }
        });
    };

    return () => {
      disposed = true;
      es.close();
    };
  }, [onBackendOffline, onError]);

  useEffect(() => {
    if (autoScroll && listRef.current) {
      listRef.current.scrollTop = listRef.current.scrollHeight;
    }
  }, [events, autoScroll]);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-800 dark:bg-slate-900">
        <div className="flex items-center gap-3">
          <Radio
            className={`h-4 w-4 ${
              connected === "open"
                ? "text-emerald-500"
                : connected === "connecting"
                  ? "text-amber-500"
                  : "text-rose-500"
            }`}
            aria-hidden="true"
          />
          <div>
            <h2 className="text-sm font-semibold text-slate-900 dark:text-white">
              Real-time Event Stream
            </h2>
            <p className="text-xs text-slate-500 dark:text-slate-400">
              SSE via <code className="font-mono">/api/bridge/events</code> —{" "}
              {connected === "open"
                ? "Live"
                : connected === "connecting"
                  ? "Connecting..."
                  : "Reconnecting..."}
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <label className="inline-flex cursor-pointer items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs font-medium text-slate-700 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200">
            <input
              type="checkbox"
              checked={autoScroll}
              onChange={(e) => setAutoScroll(e.target.checked)}
              className="rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
            />
            Auto-scroll
          </label>

          <button
            type="button"
            onClick={() => setPaused((p) => !p)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700"
          >
            {paused ? (
              <>
                <Play className="h-3.5 w-3.5 text-emerald-500" aria-hidden="true" />
                Resume Stream
              </>
            ) : (
              <>
                <Pause className="h-3.5 w-3.5 text-amber-500" aria-hidden="true" />
                Pause Stream
              </>
            )}
          </button>

          <button
            type="button"
            onClick={() => setEvents([])}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700"
          >
            <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
            Clear
          </button>
        </div>
      </div>

      <div
        ref={listRef}
        role="log"
        aria-live="polite"
        aria-label="Live bridge events"
        className="h-[460px] overflow-y-auto rounded-2xl border border-slate-200 bg-white p-4 font-mono text-xs shadow-sm dark:border-slate-800 dark:bg-slate-900"
      >
        {events.length === 0 ? (
          <div className="flex h-full flex-col items-center justify-center text-center font-sans text-slate-500 dark:text-slate-400">
            <p className="text-sm font-medium">Waiting for events...</p>
            <p className="mt-1 text-xs">
              Events appear automatically as jobs are queued, executed, or state changes occur.
            </p>
          </div>
        ) : (
          <ul className="space-y-2">
            {events.map((ev, idx) => (
              <li
                key={ev.id || `${ev.ts}-${idx}`}
                className="flex flex-wrap items-start gap-2.5 rounded-lg border border-slate-100 bg-slate-50/70 px-3 py-2 dark:border-slate-800 dark:bg-slate-950/60"
              >
                <span className="shrink-0 text-slate-600 tabular-nums dark:text-slate-300">
                  {ev.ts ? ev.ts.replace("T", " ").slice(0, 19) : "--:--:--"}
                </span>
                <span
                  className={`shrink-0 rounded-md border px-2 py-0.5 text-[11px] font-semibold ${getEventBadgeStyle(
                    ev.type
                  )}`}
                >
                  {ev.type}
                </span>
                <span className="min-w-0 flex-1 break-all text-slate-700 dark:text-slate-300">
                  {JSON.stringify(ev.data ?? {})}
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
