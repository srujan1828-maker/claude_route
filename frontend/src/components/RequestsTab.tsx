"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  ChevronRight,
  Copy,
  RefreshCw,
  Search,
  Wrench,
  X,
} from "lucide-react";
import { fetchRequestDetail, fetchRequests } from "@/lib/api";
import type { LogRecord } from "@/lib/types";

interface RequestsTabProps {
  onError: (err: unknown) => void;
}

const STATUS_BADGES: Record<string, string> = {
  done: "bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950/60 dark:text-emerald-300 dark:border-emerald-800",
  failed:
    "bg-rose-50 text-rose-700 border-rose-200 dark:bg-rose-950/60 dark:text-rose-300 dark:border-rose-800",
  cancelled:
    "bg-amber-50 text-amber-700 border-amber-200 dark:bg-amber-950/60 dark:text-amber-300 dark:border-amber-800",
};

export function RequestsTab({ onError }: RequestsTabProps) {
  const [items, setItems] = useState<LogRecord[]>([]);
  const [total, setTotal] = useState(0);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [query, setQuery] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<string>("all");
  const [selected, setSelected] = useState<LogRecord | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [copiedField, setCopiedField] = useState<string | null>(null);
  const selectedIdRef = useRef<string | null>(null);
  const detailAbortRef = useRef<AbortController | null>(null);

  const closeDrawer = useCallback(() => {
    selectedIdRef.current = null;
    detailAbortRef.current?.abort();
    detailAbortRef.current = null;
    setSelected(null);
    setDetailLoading(false);
  }, []);

  useEffect(() => {
    const t = setTimeout(() => setDebouncedQuery(query), 250);
    return () => clearTimeout(t);
  }, [query]);

  const loadRequests = useCallback(
    async (cursor?: string | null, append = false) => {
      if (append) {
        setLoadingMore(true);
      } else {
        setLoading(true);
      }
      try {
        const res = await fetchRequests({
          limit: 30,
          cursor: cursor ?? undefined,
          status: statusFilter,
          q: debouncedQuery,
        });
        setItems((prev) => (append ? [...prev, ...res.items] : res.items));
        setNextCursor(res.next_cursor);
        setTotal(res.total);
      } catch (err) {
        onError(err);
      } finally {
        setLoading(false);
        setLoadingMore(false);
      }
    },
    [statusFilter, debouncedQuery, onError]
  );

  useEffect(() => {
    void loadRequests(null, false);
  }, [loadRequests]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        closeDrawer();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      detailAbortRef.current?.abort();
    };
  }, [closeDrawer]);

  const openDetail = async (row: LogRecord) => {
    detailAbortRef.current?.abort();
    const controller = new AbortController();
    detailAbortRef.current = controller;
    selectedIdRef.current = row.id;
    setSelected(row);
    setDetailLoading(true);
    try {
      const full = await fetchRequestDetail(row.id, controller.signal);
      if (selectedIdRef.current === row.id) {
        setSelected(full);
      }
    } catch {
      // Fall back to row summary already loaded (or aborted on close/switch)
    } finally {
      if (selectedIdRef.current === row.id) {
        setDetailLoading(false);
      }
    }
  };

  const handleCopy = async (label: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedField(label);
      setTimeout(() => setCopiedField(null), 1800);
    } catch {
      // Ignore clipboard failures
    }
  };

  return (
    <div className="w-full min-w-0 space-y-4">
      {/* Search & Filter Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-800 dark:bg-slate-900">
        <div className="flex w-full min-w-0 flex-1 flex-wrap items-center gap-3">
          <div className="relative w-full min-w-0 sm:min-w-[220px] sm:flex-1 sm:max-w-md">
            <Search
              className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400"
              aria-hidden="true"
            />
            <input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search prompt, reply, ID, tool, or error..."
              aria-label="Search requests"
              className="w-full rounded-lg border border-slate-200 bg-slate-50 py-2 pl-9 pr-3 text-xs text-slate-900 placeholder:text-slate-400 focus:border-indigo-500 focus:bg-white focus:outline-none focus:ring-2 focus:ring-indigo-500/20 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100 dark:focus:bg-slate-900"
            />
          </div>

          <select
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            aria-label="Filter requests by status"
            className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs font-medium text-slate-700 focus:border-indigo-500 focus:outline-none dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200"
          >
            <option value="all">All statuses</option>
            <option value="done">Done</option>
            <option value="failed">Failed</option>
            <option value="cancelled">Cancelled</option>
          </select>
        </div>

        <div className="flex items-center gap-3">
          <span className="text-xs text-slate-500 tabular-nums dark:text-slate-400">
            {total} total
          </span>
          <button
            type="button"
            onClick={() => void loadRequests(null, false)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700"
          >
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
            Refresh
          </button>
        </div>
      </div>

      {/* Requests Table */}
      <div className="w-full min-w-0 overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm dark:border-slate-800 dark:bg-slate-900">
        {loading ? (
          <div className="space-y-3 p-6">
            {Array.from({ length: 5 }).map((_, i) => (
              <div
                key={i}
                className="h-10 animate-pulse rounded-lg bg-slate-100 dark:bg-slate-800"
              />
            ))}
          </div>
        ) : items.length === 0 ? (
          <div className="flex flex-col items-center justify-center py-14 text-center">
            <p className="text-sm font-medium text-slate-700 dark:text-slate-200">
              No matching requests found
            </p>
            <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
              {debouncedQuery || statusFilter !== "all"
                ? "Try clearing your search or status filter."
                : "Requests processed through /v1/messages will appear here."}
            </p>
          </div>
        ) : (
          <>
            {/* Mobile stacked cards (<640px) to prevent horizontal overflow */}
            <div className="divide-y divide-slate-100 sm:hidden dark:divide-slate-800">
              {items.map((row) => (
                <button
                  key={row.id}
                  type="button"
                  onClick={() => void openDetail(row)}
                  className="flex w-full min-w-0 flex-col gap-1.5 px-4 py-3 text-left text-xs transition hover:bg-slate-50 dark:hover:bg-slate-800/60"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate font-mono font-medium text-slate-700 dark:text-slate-300">
                      {row.id.slice(0, 12)}
                    </span>
                    <span
                      className={`inline-flex shrink-0 rounded-full border px-2 py-0.5 text-[11px] font-medium capitalize ${
                        STATUS_BADGES[row.status] ??
                        "bg-slate-100 text-slate-700 border-slate-200"
                      }`}
                    >
                      {row.status}
                    </span>
                  </div>
                  <p className="line-clamp-2 break-words text-slate-800 dark:text-slate-200">
                    {row.request?.last_user_text || "(empty)"}
                  </p>
                  <div className="flex items-center justify-between gap-2 text-[11px] text-slate-500 tabular-nums dark:text-slate-400">
                    <span className="font-mono">
                      {row.ts ? row.ts.replace("T", " ").slice(0, 19) : "-"}
                    </span>
                    <span>
                      {row.latency_ms} ms • {row.tool_calls?.length ?? 0} tools
                    </span>
                  </div>
                </button>
              ))}
            </div>

            {/* Desktop table (>=640px) */}
            <div className="hidden w-full max-w-full overflow-x-auto sm:block">
              <table className="w-full border-collapse text-left text-xs">
                <thead>
                  <tr className="border-b border-slate-200 bg-slate-50/80 text-[11px] font-semibold uppercase tracking-wider text-slate-500 dark:border-slate-800 dark:bg-slate-950/60 dark:text-slate-400">
                    <th className="px-4 py-3">Timestamp</th>
                    <th className="px-4 py-3">ID</th>
                    <th className="px-4 py-3">Provider</th>
                    <th className="px-4 py-3">Last User Prompt</th>
                    <th className="px-4 py-3">Status</th>
                    <th className="px-4 py-3 text-right">Latency</th>
                    <th className="px-4 py-3 text-right">Tools</th>
                    <th className="w-8 px-3 py-3">
                      <span className="sr-only">Open details</span>
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                  {items.map((row) => (
                    <tr
                      key={row.id}
                      onClick={() => void openDetail(row)}
                      tabIndex={0}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          void openDetail(row);
                        }
                      }}
                      className="cursor-pointer transition hover:bg-slate-50 focus:bg-indigo-50/50 focus:outline-none dark:hover:bg-slate-800/60 dark:focus:bg-indigo-950/30"
                    >
                      <td className="whitespace-nowrap px-4 py-3 font-mono text-slate-600 tabular-nums dark:text-slate-300">
                        {row.ts ? row.ts.replace("T", " ").slice(0, 19) : "-"}
                      </td>
                      <td className="whitespace-nowrap px-4 py-3 font-mono font-medium text-slate-700 dark:text-slate-300">
                        {row.id.slice(0, 12)}
                      </td>
                      <td className="whitespace-nowrap px-4 py-3 text-slate-600 dark:text-slate-300">
                        <span className="inline-flex items-center gap-1 rounded bg-slate-100 px-2 py-0.5 font-mono text-[10px] dark:bg-slate-800">
                          {row.provider_name || "WebChat"}
                          {row.failover_from ? ` (from ${row.failover_from})` : ""}
                        </span>
                      </td>
                      <td className="max-w-xs truncate px-4 py-3 text-slate-800 dark:text-slate-200">
                        {row.request?.last_user_text || "(empty)"}
                      </td>
                      <td className="whitespace-nowrap px-4 py-3">
                        <span
                          className={`inline-flex rounded-full border px-2 py-0.5 text-[11px] font-medium capitalize ${
                            STATUS_BADGES[row.status] ??
                            "bg-slate-100 text-slate-700 border-slate-200"
                          }`}
                        >
                          {row.status}
                        </span>
                      </td>
                      <td className="whitespace-nowrap px-4 py-3 text-right font-mono tabular-nums text-slate-600 dark:text-slate-300">
                        {row.latency_ms} ms
                      </td>
                      <td className="whitespace-nowrap px-4 py-3 text-right tabular-nums text-slate-600 dark:text-slate-300">
                        <span className="inline-flex items-center gap-1">
                          <Wrench className="h-3 w-3 text-slate-400" aria-hidden="true" />
                          {row.tool_calls?.length ?? 0}
                        </span>
                      </td>
                      <td className="px-3 py-3 text-slate-400">
                        <ChevronRight className="h-4 w-4" aria-hidden="true" />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}

        {nextCursor && (
          <div className="border-t border-slate-200 bg-slate-50/60 px-4 py-3 text-center dark:border-slate-800 dark:bg-slate-950/40">
            <button
              type="button"
              disabled={loadingMore}
              onClick={() => void loadRequests(nextCursor, true)}
              className="rounded-lg border border-slate-200 bg-white px-4 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200"
            >
              {loadingMore ? "Loading..." : "Load more"}
            </button>
          </div>
        )}
      </div>

      {/* Slide-over Detail Drawer */}
      {selected && (
        <div
          className="fixed inset-0 z-50 flex justify-end bg-slate-950/50 backdrop-blur-xs"
          onClick={closeDrawer}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-label={`Request details ${selected.id}`}
            onClick={(e) => e.stopPropagation()}
            className="flex h-full w-full max-w-2xl flex-col border-l border-slate-200 bg-white shadow-2xl dark:border-slate-800 dark:bg-slate-900"
          >
            <div className="flex items-center justify-between border-b border-slate-200 px-6 py-4 dark:border-slate-800">
              <div>
                <h2 className="font-mono text-sm font-semibold text-slate-900 dark:text-white">
                  {selected.id}
                </h2>
                <p className="text-xs text-slate-500 dark:text-slate-400">
                  {selected.ts} • {selected.model} • {selected.latency_ms} ms
                </p>
              </div>
              <button
                type="button"
                onClick={closeDrawer}
                aria-label="Close request drawer"
                className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-100 hover:text-slate-700 dark:text-slate-400 dark:hover:bg-slate-800 dark:hover:text-slate-200"
              >
                <X className="h-5 w-5" aria-hidden="true" />
              </button>
            </div>

            <div className="flex-1 space-y-5 overflow-y-auto p-6 text-xs">
              {detailLoading && (
                <p className="text-xs text-slate-600 dark:text-slate-300">
                  Refreshing full record...
                </p>
              )}

              {/* Metadata grid */}
              <div className="grid grid-cols-2 gap-3 rounded-xl border border-slate-200 bg-slate-50 p-4 sm:grid-cols-4 dark:border-slate-800 dark:bg-slate-950">
                <div>
                  <div className="text-[11px] text-slate-500">Status</div>
                  <div className="mt-0.5 font-semibold capitalize text-slate-900 dark:text-white">
                    {selected.status}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-slate-500">Stop Reason</div>
                  <div className="mt-0.5 font-mono text-slate-900 dark:text-white">
                    {selected.stop_reason}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-slate-500">Tokens Est.</div>
                  <div className="mt-0.5 font-mono tabular-nums text-slate-900 dark:text-white">
                    in: {selected.tokens_est?.input ?? 0} / out:{" "}
                    {selected.tokens_est?.output ?? 0}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-slate-500">Messages / Tools</div>
                  <div className="mt-0.5 font-mono tabular-nums text-slate-900 dark:text-white">
                    {selected.request?.n_messages ?? 0} msgs /{" "}
                    {selected.request?.n_tools ?? 0} tools
                  </div>
                </div>
              </div>

              {selected.error && (
                <div className="rounded-xl border border-rose-200 bg-rose-50 p-4 text-rose-900 dark:border-rose-900 dark:bg-rose-950/40 dark:text-rose-200">
                  <div className="font-semibold">Error</div>
                  <pre className="mt-1 whitespace-pre-wrap break-all font-mono text-xs">
                    {selected.error}
                  </pre>
                </div>
              )}

              <div>
                <div className="mb-1.5 flex items-center justify-between">
                  <h3 className="font-semibold text-slate-700 dark:text-slate-200">
                    Last User Text
                  </h3>
                  <button
                    type="button"
                    onClick={() =>
                      void handleCopy(
                        "user_text",
                        selected.request?.last_user_text || ""
                      )
                    }
                    className="inline-flex items-center gap-1 text-[11px] text-indigo-600 hover:underline dark:text-indigo-400"
                  >
                    <Copy className="h-3 w-3" aria-hidden="true" />
                    {copiedField === "user_text" ? "Copied" : "Copy"}
                  </button>
                </div>
                <pre className="max-h-48 overflow-auto whitespace-pre-wrap rounded-xl border border-slate-200 bg-slate-50 p-3 font-mono text-slate-800 dark:border-slate-800 dark:bg-slate-950 dark:text-slate-200">
                  {selected.request?.last_user_text || "(empty)"}
                </pre>
              </div>

              <div>
                <div className="mb-1.5 flex items-center justify-between">
                  <h3 className="font-semibold text-slate-700 dark:text-slate-200">
                    Reply Text
                  </h3>
                  <button
                    type="button"
                    onClick={() =>
                      void handleCopy("reply_text", selected.reply_text || "")
                    }
                    className="inline-flex items-center gap-1 text-[11px] text-indigo-600 hover:underline dark:text-indigo-400"
                  >
                    <Copy className="h-3 w-3" aria-hidden="true" />
                    {copiedField === "reply_text" ? "Copied" : "Copy"}
                  </button>
                </div>
                <pre className="max-h-64 overflow-auto whitespace-pre-wrap rounded-xl border border-slate-200 bg-slate-50 p-3 font-mono text-slate-800 dark:border-slate-800 dark:bg-slate-950 dark:text-slate-200">
                  {selected.reply_text || "(empty)"}
                </pre>
              </div>

              <div>
                <h3 className="mb-1.5 font-semibold text-slate-700 dark:text-slate-200">
                  Tool Calls ({selected.tool_calls?.length ?? 0})
                </h3>
                <pre className="max-h-56 overflow-auto rounded-xl border border-slate-200 bg-slate-50 p-3 font-mono text-slate-800 dark:border-slate-800 dark:bg-slate-950 dark:text-slate-200">
                  {JSON.stringify(selected.tool_calls ?? [], null, 2)}
                </pre>
              </div>

              <div>
                <h3 className="mb-1.5 font-semibold text-slate-700 dark:text-slate-200">
                  Full Flattened Prompt
                </h3>
                {selected.full_prompt ? (
                  <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded-xl border border-slate-200 bg-slate-50 p-3 font-mono text-slate-800 dark:border-slate-800 dark:bg-slate-950 dark:text-slate-200">
                    {selected.full_prompt}
                  </pre>
                ) : (
                  <p className="rounded-xl border border-dashed border-slate-200 p-3 text-slate-500 dark:border-slate-800 dark:text-slate-400">
                    Full prompt logging is disabled (enable{" "}
                    <code className="font-mono">log_full_prompts</code> in Controls
                    to capture).
                  </p>
                )}
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
