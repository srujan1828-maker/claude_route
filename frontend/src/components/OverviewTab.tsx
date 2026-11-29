"use client";

import React, { useMemo, useState } from "react";
import {
  Activity,
  AlertTriangle,
  Clock,
  Cloud,
  Cpu,
  Layers,
  RefreshCw,
  ShieldAlert,
  XCircle,
} from "lucide-react";
import {
  Area,
  AreaChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { cancelJob } from "@/lib/api";
import type { AdminStatus, StatsResponse } from "@/lib/types";
import { StatusPill } from "./StatusPill";

interface OverviewTabProps {
  status: AdminStatus | null;
  stats: StatsResponse | null;
  loading: boolean;
  error: string | null;
  onRefresh: () => void;
  onError: (err: unknown) => void;
}

function formatUptime(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return "0s";
  const s = Math.floor(seconds);
  const days = Math.floor(s / 86400);
  const hours = Math.floor((s % 86400) / 3600);
  const mins = Math.floor((s % 3600) / 60);
  const rem = s % 60;
  if (days > 0) return `${days}d ${hours}h ${mins}m`;
  if (hours > 0) return `${hours}h ${mins}m ${rem}s`;
  if (mins > 0) return `${mins}m ${rem}s`;
  return `${rem}s`;
}

function formatRelativeTime(iso: string | null | undefined): string {
  if (!iso) return "Never";
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return iso;
  const diffSec = Math.max(0, Math.floor((Date.now() - ms) / 1000));
  if (diffSec < 60) return `${diffSec}s ago`;
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
  return `${Math.floor(diffSec / 86400)}d ago`;
}

export function OverviewTab({
  status,
  stats,
  loading,
  error,
  onRefresh,
  onError,
}: OverviewTabProps) {
  const [cancelling, setCancelling] = useState(false);

  const sparklineData = useMemo(() => {
    const hourly = stats?.hourly ?? [];
    if (hourly.length === 0) return [];
    return hourly.slice(-24).map((h) => ({
      bucket: h.bucket.length > 10 ? h.bucket.slice(11, 16) : h.bucket,
      reqPerMin: Number((h.count / 60).toFixed(2)),
      count: h.count,
    }));
  }, [stats]);

  const handleCancelCurrent = async () => {
    if (!status?.current_job?.id) return;
    setCancelling(true);
    try {
      await cancelJob(status.current_job.id);
      onRefresh();
    } catch (err) {
      onError(err);
    } finally {
      setCancelling(false);
    }
  };

  if (loading && !status) {
    return (
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {Array.from({ length: 4 }).map((_, i) => (
          <div
            key={i}
            className="h-32 animate-pulse rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900"
          />
        ))}
      </div>
    );
  }

  if (!status && error) {
    return (
      <div className="rounded-xl border border-rose-200 bg-rose-50 p-6 text-rose-900 dark:border-rose-900/60 dark:bg-rose-950/30 dark:text-rose-200">
        <div className="flex items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <AlertTriangle className="h-5 w-5 shrink-0" aria-hidden="true" />
            <div>
              <h2 className="text-sm font-semibold">Unable to load status</h2>
              <p className="mt-0.5 text-xs opacity-90">{error}</p>
            </div>
          </div>
          <button
            type="button"
            onClick={onRefresh}
            className="inline-flex items-center gap-1.5 rounded-lg border border-rose-300 bg-white px-3 py-1.5 text-xs font-medium text-rose-800 hover:bg-rose-100 dark:border-rose-800 dark:bg-rose-950 dark:text-rose-200"
          >
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
            Retry
          </button>
        </div>
      </div>
    );
  }

  if (!status) {
    return null;
  }

  const needsManualIntervention =
    status.bridge_state === "logged_out" ||
    status.bridge_state === "captcha" ||
    status.bridge_state === "rate_limited";

  return (
    <div className="space-y-6">
      {/* Hero Status Banner */}
      <section
        aria-label="Bridge health summary"
        className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm dark:border-slate-800 dark:bg-slate-900"
      >
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-3">
              <StatusPill
                bridgeState={status.bridge_state}
                paused={status.paused}
                size="lg"
              />
              {status.mock_mode && (
                <span className="rounded-full border border-indigo-200 bg-indigo-50 px-2.5 py-0.5 text-xs font-medium text-indigo-700 dark:border-indigo-800 dark:bg-indigo-950/60 dark:text-indigo-300">
                  Mock Mode
                </span>
              )}
              {status.target_site && (
                <span className="rounded-full border border-slate-200 bg-slate-100 px-2.5 py-0.5 font-mono text-xs font-medium text-slate-700 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200">
                  Site: {status.target_site}
                </span>
              )}
              <span className="text-xs text-slate-500 dark:text-slate-400">
                v{status.version}
              </span>
            </div>
            <p className="text-sm text-slate-600 dark:text-slate-300">
              Browser session is{" "}
              <span className="font-medium text-slate-900 dark:text-slate-100">
                {status.browser_alive ? "alive" : "not running"}
              </span>
              {status.paused
                ? " — queue is currently paused."
                : " — accepting /v1/messages jobs."}
            </p>
          </div>

          <button
            type="button"
            onClick={onRefresh}
            aria-label="Refresh overview status"
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs font-medium text-slate-700 transition hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700"
          >
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
            Refresh
          </button>
        </div>

        {needsManualIntervention && (
          <div className="mt-4 flex items-start gap-3 rounded-xl border border-amber-200 bg-amber-50 p-4 text-xs text-amber-900 dark:border-amber-800/70 dark:bg-amber-950/40 dark:text-amber-200">
            <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
            <div>
              <p className="font-semibold">Manual intervention required</p>
              <p className="mt-1 leading-relaxed">
                The browser encountered a{" "}
                <span className="font-mono font-semibold">
                  {status.bridge_state}
                </span>{" "}
                state and paused the queue. Open your SSH-tunneled noVNC session
                (or check the Live Screenshot in Controls), resolve the prompt
                or login manually, then click <strong>Resume Queue</strong>.
              </p>
            </div>
          </div>
        )}

        {status.last_error && (
          <div className="mt-4 flex items-start gap-2.5 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-800 dark:border-rose-900/60 dark:bg-rose-950/40 dark:text-rose-200">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
            <div>
              <span className="font-semibold">Last error: </span>
              <span className="font-mono break-all">{status.last_error}</span>
            </div>
          </div>
        )}
      </section>

      {/* Primary KPI Cards */}
      <section
        aria-label="Key metrics"
        className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4"
      >
        {/* Queue Length */}
        <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm dark:border-slate-800 dark:bg-slate-900">
          <div className="flex items-center justify-between text-xs font-medium text-slate-500 dark:text-slate-400">
            <span>Queue Length</span>
            <Layers className="h-4 w-4 text-indigo-500" aria-hidden="true" />
          </div>
          <div className="mt-2 text-2xl font-bold tabular-nums text-slate-900 dark:text-white">
            {status.queue_length}
          </div>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            {status.paused ? "Queue paused" : "FIFO single-browser lock"}
          </p>
        </div>

        {/* Uptime */}
        <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm dark:border-slate-800 dark:bg-slate-900">
          <div className="flex items-center justify-between text-xs font-medium text-slate-500 dark:text-slate-400">
            <span>Uptime</span>
            <Clock className="h-4 w-4 text-emerald-500" aria-hidden="true" />
          </div>
          <div className="mt-2 text-2xl font-bold tabular-nums text-slate-900 dark:text-white">
            {formatUptime(status.uptime_seconds)}
          </div>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            Last reply:{" "}
            <span title={status.last_successful_reply_at ?? "Never"}>
              {formatRelativeTime(status.last_successful_reply_at)}
            </span>
          </p>
        </div>

        {/* Current Job */}
        <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm dark:border-slate-800 dark:bg-slate-900">
          <div className="flex items-center justify-between text-xs font-medium text-slate-500 dark:text-slate-400">
            <span>Current Job</span>
            <Cpu className="h-4 w-4 text-sky-500" aria-hidden="true" />
          </div>
          {status.current_job ? (
            <div className="mt-2 space-y-2">
              <div className="flex items-center justify-between gap-2">
                <span className="truncate font-mono text-sm font-semibold text-slate-900 dark:text-white">
                  {status.current_job.id}
                </span>
                <span className="rounded bg-sky-100 px-1.5 py-0.5 text-[11px] font-medium text-sky-800 tabular-nums dark:bg-sky-950 dark:text-sky-300">
                  {(status.current_job.elapsed_ms / 1000).toFixed(1)}s
                </span>
              </div>
              <button
                type="button"
                onClick={handleCancelCurrent}
                disabled={cancelling}
                className="inline-flex items-center gap-1 rounded-md border border-rose-200 bg-rose-50 px-2.5 py-1 text-xs font-medium text-rose-700 hover:bg-rose-100 disabled:opacity-50 dark:border-rose-900 dark:bg-rose-950/60 dark:text-rose-300"
              >
                <XCircle className="h-3.5 w-3.5" aria-hidden="true" />
                {cancelling ? "Cancelling..." : "Cancel Job"}
              </button>
            </div>
          ) : (
            <>
              <div className="mt-2 text-lg font-semibold text-slate-600 dark:text-slate-300">
                Idle
              </div>
              <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                No active prompt running
              </p>
            </>
          )}
        </div>

        {/* Drive / Storage Sync */}
        <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm dark:border-slate-800 dark:bg-slate-900">
          <div className="flex items-center justify-between text-xs font-medium text-slate-500 dark:text-slate-400">
            <span>Storage Sync</span>
            <Cloud className="h-4 w-4 text-violet-500" aria-hidden="true" />
          </div>
          <div className="mt-2 flex items-center gap-2">
            <span className="text-lg font-bold capitalize text-slate-900 dark:text-white">
              {status.drive_sync.backend}
            </span>
            <span
              className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                status.drive_sync.last_sync_status === "error"
                  ? "bg-rose-100 text-rose-800 dark:bg-rose-950 dark:text-rose-200"
                  : status.drive_sync.dirty
                    ? "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-200"
                    : "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-200"
              }`}
            >
              {status.drive_sync.last_sync_status}
              {status.drive_sync.dirty ? " (dirty)" : ""}
            </span>
          </div>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            Last sync: {formatRelativeTime(status.drive_sync.last_sync_at)}
          </p>
        </div>
      </section>

      {/* Requests / min Sparkline */}
      <section
        aria-label="Requests per minute sparkline"
        className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm dark:border-slate-800 dark:bg-slate-900"
      >
        <div className="mb-4 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Activity className="h-4 w-4 text-indigo-500" aria-hidden="true" />
            <h2 className="text-sm font-semibold text-slate-900 dark:text-white">
              Requests / min (Recent Hourly Rate)
            </h2>
          </div>
          {stats && (
            <span className="text-xs text-slate-500 tabular-nums dark:text-slate-400">
              Total: {stats.total_requests} requests
            </span>
          )}
        </div>

        {sparklineData.length === 0 ? (
          <div className="flex h-40 items-center justify-center rounded-xl border border-dashed border-slate-200 text-xs text-slate-500 dark:border-slate-800 dark:text-slate-400">
            No request activity recorded yet. Send a prompt to see throughput.
          </div>
        ) : (
          <div className="h-44 w-full">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart
                data={sparklineData}
                margin={{ top: 8, right: 8, left: -18, bottom: 0 }}
              >
                <defs>
                  <linearGradient id="reqGradient" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="5%" stopColor="#6366f1" stopOpacity={0.35} />
                    <stop offset="95%" stopColor="#6366f1" stopOpacity={0} />
                  </linearGradient>
                </defs>
                <XAxis
                  dataKey="bucket"
                  tick={{ fontSize: 11, fill: "#94a3b8" }}
                  axisLine={false}
                  tickLine={false}
                />
                <YAxis
                  tick={{ fontSize: 11, fill: "#94a3b8" }}
                  axisLine={false}
                  tickLine={false}
                />
                <Tooltip
                  contentStyle={{
                    borderRadius: "0.75rem",
                    border: "1px solid #334155",
                    backgroundColor: "#0f172a",
                    color: "#f8fafc",
                    fontSize: "12px",
                  }}
                />
                <Area
                  type="monotone"
                  dataKey="reqPerMin"
                  name="Req/min"
                  stroke="#6366f1"
                  strokeWidth={2}
                  fill="url(#reqGradient)"
                />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        )}
      </section>
    </div>
  );
}
