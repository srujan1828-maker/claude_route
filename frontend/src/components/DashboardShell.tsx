"use client";

import React, { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import {
  Activity,
  BarChart3,
  BookOpen,
  Cable,
  Cpu,
  ListFilter,
  LogOut,
  Radio,
  RefreshCw,
  Settings,
  Sliders,
  TerminalSquare,
  WifiOff,
} from "lucide-react";
import { BridgeApiError, fetchStats, fetchStatus } from "@/lib/api";
import type { AdminStatus, StatsResponse } from "@/lib/types";
import { ConnectTab } from "./ConnectTab";
import { ControlsTab } from "./ControlsTab";
import { LiveFeedTab } from "./LiveFeedTab";
import { ObsidianTab } from "./ObsidianTab";
import { OverviewTab } from "./OverviewTab";
import { ProvidersTab } from "./ProvidersTab";
import { RequestsTab } from "./RequestsTab";
import { SettingsTab } from "./SettingsTab";
import { StatsTab } from "./StatsTab";
import { StatusPill } from "./StatusPill";
import { ThemeToggle } from "./ThemeToggle";

export type DashboardTab =
  | "overview"
  | "providers"
  | "obsidian"
  | "live"
  | "requests"
  | "stats"
  | "connect"
  | "controls"
  | "settings";

const TABS: Array<{
  id: DashboardTab;
  label: string;
  icon: React.ComponentType<{ className?: string }>;
}> = [
  { id: "overview", label: "Overview", icon: Activity },
  { id: "providers", label: "AI Providers", icon: Cpu },
  { id: "obsidian", label: "Obsidian Brain", icon: BookOpen },
  { id: "live", label: "Live feed", icon: Radio },
  { id: "requests", label: "Requests", icon: ListFilter },
  { id: "stats", label: "Stats", icon: BarChart3 },
  { id: "connect", label: "Connect", icon: Cable },
  { id: "controls", label: "Controls", icon: Sliders },
  { id: "settings", label: "Settings", icon: Settings },
];

const RETRY_INTERVAL_SECONDS = 5;

export function DashboardShell() {
  const router = useRouter();
  const [activeTab, setActiveTab] = useState<DashboardTab>("overview");
  const [status, setStatus] = useState<AdminStatus | null>(null);
  const [stats, setStats] = useState<StatsResponse | null>(null);
  const [loadingStatus, setLoadingStatus] = useState(true);
  const [loadingStats, setLoadingStats] = useState(true);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [backendOffline, setBackendOffline] = useState(false);
  const [retryCountdown, setRetryCountdown] = useState(RETRY_INTERVAL_SECONDS);

  const handleApiError = useCallback(
    (err: unknown) => {
      if (err instanceof BridgeApiError) {
        if (err.unauthorized) {
          router.replace("/login");
          return;
        }
        if (err.offline || err.status === 502) {
          setBackendOffline(true);
        }
      }
    },
    [router]
  );

  const loadStatus = useCallback(async () => {
    try {
      const data = await fetchStatus();
      setStatus(data);
      setStatusError(null);
      setBackendOffline(false);
      setRetryCountdown(RETRY_INTERVAL_SECONDS);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Failed to fetch status";
      setStatusError(msg);
      handleApiError(err);
    } finally {
      setLoadingStatus(false);
    }
  }, [handleApiError]);

  const loadStats = useCallback(async () => {
    try {
      const data = await fetchStats();
      setStats(data);
    } catch (err) {
      handleApiError(err);
    } finally {
      setLoadingStats(false);
    }
  }, [handleApiError]);

  useEffect(() => {
    void loadStatus();
    void loadStats();
  }, [loadStatus, loadStats]);

  useEffect(() => {
    if (activeTab === "overview" || activeTab === "stats") {
      void loadStats();
    }
  }, [activeTab, loadStats]);

  // Periodic polling + offline retry countdown
  useEffect(() => {
    const interval = setInterval(() => {
      setRetryCountdown((prev) => {
        if (prev <= 1) {
          void loadStatus();
          if (activeTab === "overview" || activeTab === "stats") {
            void loadStats();
          }
          return RETRY_INTERVAL_SECONDS;
        }
        return prev - 1;
      });
    }, 1000);
    return () => clearInterval(interval);
  }, [loadStatus, loadStats, activeTab]);

  const handleLogout = async () => {
    await fetch("/api/auth/logout", { method: "POST" }).catch(() => null);
    router.replace("/login");
    router.refresh();
  };

  return (
    <div className="min-h-screen overflow-x-hidden bg-slate-50 text-slate-900 dark:bg-slate-950 dark:text-slate-100">
      {/* Top Header */}
      <header className="sticky top-0 z-30 border-b border-slate-200 bg-white/90 backdrop-blur-md dark:border-slate-800 dark:bg-slate-950/90">
        <div className="mx-auto flex max-w-7xl items-center justify-between gap-2 px-4 py-3 sm:gap-4 sm:px-6">
          <div className="flex min-w-0 items-center gap-2.5 sm:gap-3">
            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-indigo-600 text-white shadow-sm">
              <TerminalSquare className="h-5 w-5" aria-hidden="true" />
            </div>
            <div className="min-w-0">
              <h1 className="truncate text-sm font-bold tracking-tight text-slate-900 sm:text-base dark:text-white">
                WebChat Bridge
              </h1>
              <p className="hidden truncate text-[11px] text-slate-500 sm:block dark:text-slate-400">
                Anthropic API Proxy &amp; Browser Control
              </p>
            </div>
          </div>

          <div className="flex shrink-0 items-center gap-2 sm:gap-2.5">
            {status && !backendOffline && (
              <div>
                <StatusPill
                  bridgeState={status.bridge_state}
                  paused={status.paused}
                />
              </div>
            )}
            <ThemeToggle />
            <button
              type="button"
              onClick={handleLogout}
              aria-label="Sign out"
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 shadow-sm transition hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200 dark:hover:bg-slate-800"
            >
              <LogOut className="h-3.5 w-3.5" aria-hidden="true" />
              <span className="hidden sm:inline">Sign out</span>
            </button>
          </div>
        </div>

        {/* Navigation Tabs */}
        <nav
          aria-label="Dashboard sections"
          className="mx-auto max-w-7xl overflow-x-auto px-4 sm:px-6"
        >
          <div role="tablist" className="flex gap-1 border-t border-slate-100 py-1.5 dark:border-slate-900">
            {TABS.map((tab) => {
              const Icon = tab.icon;
              const isActive = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  aria-selected={isActive}
                  onClick={() => setActiveTab(tab.id)}
                  className={`inline-flex shrink-0 items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
                    isActive
                      ? "bg-indigo-50 text-indigo-700 dark:bg-indigo-950/70 dark:text-indigo-300"
                      : "text-slate-600 hover:bg-slate-100 hover:text-slate-900 dark:text-slate-400 dark:hover:bg-slate-900 dark:hover:text-slate-200"
                  }`}
                >
                  <Icon className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{tab.label}</span>
                </button>
              );
            })}
          </div>
        </nav>
      </header>

      {/* Global Backend Offline Banner */}
      {backendOffline && (
        <div
          role="alert"
          className="border-b border-rose-200 bg-rose-50 px-4 py-3 text-rose-900 dark:border-rose-900/70 dark:bg-rose-950/60 dark:text-rose-100"
        >
          <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 text-xs">
            <div className="flex items-center gap-2.5">
              <WifiOff className="h-4 w-4 shrink-0 text-rose-600 dark:text-rose-400" aria-hidden="true" />
              <span>
                <strong>Backend offline</strong> — unable to reach the FastAPI
                bridge server. Retrying automatically in{" "}
                <span className="font-mono font-semibold tabular-nums">
                  {retryCountdown}s
                </span>
                .
              </span>
            </div>
            <button
              type="button"
              onClick={() => {
                setRetryCountdown(RETRY_INTERVAL_SECONDS);
                void loadStatus();
              }}
              className="inline-flex items-center gap-1 rounded-md border border-rose-300 bg-white px-2.5 py-1 font-medium text-rose-800 hover:bg-rose-100 dark:border-rose-800 dark:bg-rose-950 dark:text-rose-200"
            >
              <RefreshCw className="h-3 w-3" aria-hidden="true" />
              Retry now
            </button>
          </div>
        </div>
      )}

      {/* Main Content */}
      <main className="mx-auto w-full min-w-0 max-w-7xl px-4 py-6 sm:px-6">
        {activeTab === "overview" && (
          <OverviewTab
            status={status}
            stats={stats}
            loading={loadingStatus}
            error={statusError}
            onRefresh={() => {
              void loadStatus();
              void loadStats();
            }}
            onError={handleApiError}
          />
        )}

        {activeTab === "providers" && (
          <ProvidersTab onError={handleApiError} />
        )}

        {activeTab === "obsidian" && (
          <ObsidianTab onError={handleApiError} />
        )}

        {activeTab === "live" && (
          <LiveFeedTab
            onBackendOffline={() => setBackendOffline(true)}
            onError={handleApiError}
          />
        )}

        {activeTab === "requests" && <RequestsTab onError={handleApiError} />}

        {activeTab === "stats" && (
          <StatsTab
            stats={stats}
            loading={loadingStats}
            onRefresh={() => void loadStats()}
          />
        )}

        {activeTab === "connect" && <ConnectTab onError={handleApiError} />}

        {activeTab === "controls" && (
          <ControlsTab
            status={status}
            onRefreshStatus={() => void loadStatus()}
            onError={handleApiError}
          />
        )}

        {activeTab === "settings" && <SettingsTab status={status} />}
      </main>
    </div>
  );
}
