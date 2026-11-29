"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Camera,
  CloudUpload,
  Download,
  PauseCircle,
  PlayCircle,
  RotateCcw,
  Save,
  Sliders,
} from "lucide-react";
import {
  BridgeApiError,
  fetchRuntimeConfig,
  fetchScreenshotBlob,
  fetchSites,
  forceSync,
  pauseQueue,
  restartBrowser,
  resumeQueue,
  updateRuntimeConfig,
} from "@/lib/api";
import type { AdminStatus, ConversationMode, RuntimeConfig } from "@/lib/types";

interface ControlsTabProps {
  status: AdminStatus | null;
  onRefreshStatus: () => void;
  onError: (err: unknown) => void;
}

export function ControlsTab({
  status,
  onRefreshStatus,
  onError,
}: ControlsTabProps) {
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<{
    type: "ok" | "err";
    text: string;
  } | null>(null);
  const [confirmRestart, setConfirmRestart] = useState(false);

  // Screenshot viewer
  const [screenshotUrl, setScreenshotUrl] = useState<string | null>(null);
  const [screenshotAt, setScreenshotAt] = useState<string | null>(null);
  const [screenshotLoading, setScreenshotLoading] = useState(false);
  const prevUrlRef = useRef<string | null>(null);

  // Runtime config form
  const [config, setConfig] = useState<RuntimeConfig | null>(null);
  const [draftNumbers, setDraftNumbers] = useState<{
    reply_timeout_seconds: string;
    reply_stable_seconds: string;
    max_tool_result_chars: string;
  }>({
    reply_timeout_seconds: "180",
    reply_stable_seconds: "1.5",
    max_tool_result_chars: "12000",
  });
  const [configLoading, setConfigLoading] = useState(true);
  const [savingConfig, setSavingConfig] = useState(false);
  const [availableSites, setAvailableSites] = useState<string[]>([
    "chatgpt",
    "gemini",
    "mock",
  ]);

  const syncDraftFromConfig = (cfg: RuntimeConfig) => {
    setConfig(cfg);
    setDraftNumbers({
      reply_timeout_seconds: String(cfg.reply_timeout_seconds),
      reply_stable_seconds: String(cfg.reply_stable_seconds),
      max_tool_result_chars: String(cfg.max_tool_result_chars),
    });
  };

  const loadConfig = useCallback(async () => {
    setConfigLoading(true);
    try {
      const [data, sitesRes] = await Promise.all([
        fetchRuntimeConfig(),
        fetchSites().catch(() => null),
      ]);
      if (sitesRes?.sites?.length) {
        setAvailableSites(sitesRes.sites);
      }
      syncDraftFromConfig(data);
    } catch (err) {
      onError(err);
    } finally {
      setConfigLoading(false);
    }
  }, [onError]);

  useEffect(() => {
    void loadConfig();
  }, [loadConfig]);

  useEffect(() => {
    return () => {
      if (prevUrlRef.current) {
        URL.revokeObjectURL(prevUrlRef.current);
      }
    };
  }, []);

  const showOk = (text: string) => {
    setFeedback({ type: "ok", text });
  };

  const handleAction = async (
    key: string,
    fn: () => Promise<void>,
    successMsg: string
  ) => {
    setBusyAction(key);
    setFeedback(null);
    try {
      await fn();
      showOk(successMsg);
      onRefreshStatus();
    } catch (err) {
      onError(err);
      setFeedback({
        type: "err",
        text: err instanceof Error ? err.message : "Action failed",
      });
    } finally {
      setBusyAction(null);
    }
  };

  const handleCaptureScreenshot = async () => {
    setScreenshotLoading(true);
    setFeedback(null);
    try {
      const blob = await fetchScreenshotBlob();
      const nextUrl = URL.createObjectURL(blob);
      if (prevUrlRef.current) {
        URL.revokeObjectURL(prevUrlRef.current);
      }
      prevUrlRef.current = nextUrl;
      setScreenshotUrl(nextUrl);
      setScreenshotAt(new Date().toLocaleTimeString());
    } catch (err) {
      onError(err);
      setFeedback({
        type: "err",
        text:
          err instanceof Error ? err.message : "Failed to capture screenshot",
      });
    } finally {
      setScreenshotLoading(false);
    }
  };

  const handleDownloadLog = async (fmt: "jsonl" | "md") => {
    setBusyAction(`export_${fmt}`);
    try {
      const res = await fetch(`/api/bridge/export?format=${fmt}`, {
        cache: "no-store",
      });
      if (!res.ok) {
        throw new BridgeApiError(`Export failed (HTTP ${res.status})`, {
          status: res.status,
          offline: res.status === 502,
          unauthorized: res.status === 401,
        });
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = fmt === "md" ? "bridge_log.md" : "bridge_log.jsonl";
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      onError(err);
    } finally {
      setBusyAction(null);
    }
  };

  const handleNumericChange = (
    field: "reply_timeout_seconds" | "reply_stable_seconds" | "max_tool_result_chars",
    raw: string,
    min: number,
    max: number
  ) => {
    setDraftNumbers((prev) => ({ ...prev, [field]: raw }));
    if (raw.trim() === "") return;
    const parsed = Number(raw);
    if (!Number.isFinite(parsed) || parsed < min || parsed > max) return;
    setConfig((prev) => (prev ? { ...prev, [field]: parsed } : prev));
  };

  const handleSaveConfig = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!config) return;

    const timeoutVal = Number(draftNumbers.reply_timeout_seconds);
    const stableVal = Number(draftNumbers.reply_stable_seconds);
    const maxCharsVal = Number(draftNumbers.max_tool_result_chars);

    if (
      !Number.isFinite(timeoutVal) ||
      !Number.isInteger(timeoutVal) ||
      timeoutVal < 10 ||
      timeoutVal > 900
    ) {
      setFeedback({
        type: "err",
        text: "Reply Timeout must be an integer between 10 and 900 seconds.",
      });
      return;
    }
    if (!Number.isFinite(stableVal) || stableVal < 0.2 || stableVal > 30) {
      setFeedback({
        type: "err",
        text: "Reply Stable Window must be between 0.2 and 30 seconds.",
      });
      return;
    }
    if (
      !Number.isFinite(maxCharsVal) ||
      !Number.isInteger(maxCharsVal) ||
      maxCharsVal < 500 ||
      maxCharsVal > 200000
    ) {
      setFeedback({
        type: "err",
        text: "Max Tool Result Chars must be an integer between 500 and 200000.",
      });
      return;
    }

    const payload: RuntimeConfig = {
      ...config,
      reply_timeout_seconds: timeoutVal,
      reply_stable_seconds: stableVal,
      max_tool_result_chars: maxCharsVal,
    };

    setSavingConfig(true);
    setFeedback(null);
    try {
      const updated = await updateRuntimeConfig(payload);
      syncDraftFromConfig(updated);
      onRefreshStatus();
      showOk("Runtime configuration saved.");
    } catch (err) {
      onError(err);
      setFeedback({
        type: "err",
        text:
          err instanceof Error ? err.message : "Failed to save configuration",
      });
    } finally {
      setSavingConfig(false);
    }
  };

  const isPaused = Boolean(status?.paused);

  return (
    <div className="space-y-6">
      {feedback && (
        <div
          role="status"
          className={`rounded-xl border px-4 py-3 text-xs font-medium ${
            feedback.type === "ok"
              ? "border-emerald-200 bg-emerald-50 text-emerald-800 dark:border-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-200"
              : "border-rose-200 bg-rose-50 text-rose-800 dark:border-rose-800 dark:bg-rose-950/40 dark:text-rose-200"
          }`}
        >
          {feedback.text}
        </div>
      )}

      {/* Operations & Exports */}
      <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm dark:border-slate-800 dark:bg-slate-900">
        <h2 className="text-sm font-semibold text-slate-900 dark:text-white">
          Queue, Browser & Log Operations
        </h2>
        <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
          Control job processing, trigger Drive sync, restart Playwright, or
          export redacted request logs.
        </p>

        <div className="mt-4 flex flex-wrap gap-2.5">
          {isPaused ? (
            <button
              type="button"
              disabled={busyAction !== null}
              onClick={() =>
                void handleAction(
                  "resume",
                  async () => {
                    await resumeQueue();
                  },
                  "Queue resumed."
                )
              }
              className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-emerald-500 disabled:opacity-50"
            >
              <PlayCircle className="h-4 w-4" aria-hidden="true" />
              {busyAction === "resume" ? "Resuming..." : "Resume Queue"}
            </button>
          ) : (
            <button
              type="button"
              disabled={busyAction !== null}
              onClick={() =>
                void handleAction(
                  "pause",
                  async () => {
                    await pauseQueue();
                  },
                  "Queue paused."
                )
              }
              className="inline-flex items-center gap-1.5 rounded-lg border border-violet-300 bg-violet-50 px-3.5 py-2 text-xs font-semibold text-violet-900 hover:bg-violet-100 disabled:opacity-50 dark:border-violet-800 dark:bg-violet-950/50 dark:text-violet-200"
            >
              <PauseCircle className="h-4 w-4" aria-hidden="true" />
              {busyAction === "pause" ? "Pausing..." : "Pause Queue"}
            </button>
          )}

          <button
            type="button"
            disabled={busyAction !== null}
            onClick={() => setConfirmRestart((v) => !v)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-amber-300 bg-amber-50 px-3.5 py-2 text-xs font-semibold text-amber-900 hover:bg-amber-100 disabled:opacity-50 dark:border-amber-800 dark:bg-amber-950/50 dark:text-amber-200"
          >
            <RotateCcw className="h-4 w-4" aria-hidden="true" />
            Restart Browser
          </button>

          <button
            type="button"
            disabled={busyAction !== null}
            onClick={() =>
              void handleAction(
                "sync",
                async () => {
                  await forceSync();
                },
                "Storage sync triggered."
              )
            }
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3.5 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200"
          >
            <CloudUpload className="h-4 w-4" aria-hidden="true" />
            {busyAction === "sync" ? "Syncing..." : "Force Drive Sync"}
          </button>

          <button
            type="button"
            disabled={busyAction !== null}
            onClick={() => void handleDownloadLog("jsonl")}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3.5 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200"
          >
            <Download className="h-4 w-4" aria-hidden="true" />
            Download .jsonl
          </button>

          <button
            type="button"
            disabled={busyAction !== null}
            onClick={() => void handleDownloadLog("md")}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3.5 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200"
          >
            <Download className="h-4 w-4" aria-hidden="true" />
            Download .md
          </button>
        </div>

        {confirmRestart && (
          <div className="mt-4 rounded-xl border border-amber-300 bg-amber-50 p-4 text-xs text-amber-950 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-100">
            <p className="font-semibold">Confirm Browser Restart</p>
            <p className="mt-1 opacity-90">
              Restarting closes and relaunches the persistent Playwright Chromium
              context. Active page state will reset.
            </p>
            <div className="mt-3 flex gap-2">
              <button
                type="button"
                disabled={busyAction === "restart"}
                onClick={() => {
                  setConfirmRestart(false);
                  void handleAction(
                    "restart",
                    async () => {
                      await restartBrowser();
                    },
                    "Browser restarted."
                  );
                }}
                className="rounded-lg bg-amber-600 px-3 py-1.5 font-semibold text-white hover:bg-amber-500"
              >
                Confirm Restart
              </button>
              <button
                type="button"
                onClick={() => setConfirmRestart(false)}
                className="rounded-lg border border-amber-300 bg-white px-3 py-1.5 font-medium text-amber-900 dark:border-amber-700 dark:bg-slate-900 dark:text-amber-200"
              >
                Cancel
              </button>
            </div>
          </div>
        )}
      </section>

      <div className="grid gap-6 lg:grid-cols-2">
        {/* Live Screenshot Viewer */}
        <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm dark:border-slate-800 dark:bg-slate-900">
          <div className="mb-4 flex items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-slate-900 dark:text-white">
                Live Screenshot Viewer
              </h2>
              <p className="text-xs text-slate-500 dark:text-slate-400">
                {screenshotAt
                  ? `Captured at ${screenshotAt}`
                  : "On-demand PNG snapshot of the active browser tab"}
              </p>
            </div>
            <button
              type="button"
              disabled={screenshotLoading}
              onClick={handleCaptureScreenshot}
              className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-semibold text-white hover:bg-slate-800 disabled:opacity-50 dark:bg-slate-100 dark:text-slate-900 dark:hover:bg-slate-200"
            >
              <Camera className="h-3.5 w-3.5" aria-hidden="true" />
              {screenshotLoading
                ? "Capturing..."
                : screenshotUrl
                  ? "Refresh"
                  : "Capture"}
            </button>
          </div>

          {screenshotUrl ? (
            <div className="overflow-hidden rounded-xl border border-slate-200 bg-slate-950 dark:border-slate-800">
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img
                src={screenshotUrl}
                alt="Live browser tab screenshot"
                className="h-auto w-full object-contain"
              />
            </div>
          ) : (
            <div className="flex h-64 flex-col items-center justify-center rounded-xl border border-dashed border-slate-200 bg-slate-50/50 text-center text-xs text-slate-500 dark:border-slate-800 dark:bg-slate-950/50 dark:text-slate-400">
              <Camera className="mb-2 h-6 w-6 opacity-40" aria-hidden="true" />
              Click <strong>Capture</strong> to inspect the current browser
              state.
            </div>
          )}
        </section>

        {/* Runtime Config Form */}
        <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm dark:border-slate-800 dark:bg-slate-900">
          <div className="mb-4 flex items-center gap-2">
            <Sliders className="h-4 w-4 text-indigo-500" aria-hidden="true" />
            <h2 className="text-sm font-semibold text-slate-900 dark:text-white">
              Runtime Configuration
            </h2>
          </div>

          {configLoading || !config ? (
            <div className="space-y-3">
              {Array.from({ length: 4 }).map((_, i) => (
                <div
                  key={i}
                  className="h-10 animate-pulse rounded-lg bg-slate-100 dark:bg-slate-800"
                />
              ))}
            </div>
          ) : (
            <form onSubmit={handleSaveConfig} className="space-y-4 text-xs">
              <div className="grid gap-4 sm:grid-cols-2">
                <label className="block space-y-1">
                  <span className="font-medium text-slate-700 dark:text-slate-300">
                    Reply Timeout (seconds)
                  </span>
                  <input
                    type="number"
                    min={10}
                    max={900}
                    value={draftNumbers.reply_timeout_seconds}
                    onChange={(e) =>
                      handleNumericChange(
                        "reply_timeout_seconds",
                        e.target.value,
                        10,
                        900
                      )
                    }
                    className="w-full rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-slate-900 focus:border-indigo-500 focus:outline-none dark:border-slate-700 dark:bg-slate-950 dark:text-white"
                  />
                </label>

                <label className="block space-y-1">
                  <span className="font-medium text-slate-700 dark:text-slate-300">
                    Reply Stable Window (seconds)
                  </span>
                  <input
                    type="number"
                    step="0.1"
                    min={0.2}
                    max={30}
                    value={draftNumbers.reply_stable_seconds}
                    onChange={(e) =>
                      handleNumericChange(
                        "reply_stable_seconds",
                        e.target.value,
                        0.2,
                        30
                      )
                    }
                    className="w-full rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-slate-900 focus:border-indigo-500 focus:outline-none dark:border-slate-700 dark:bg-slate-950 dark:text-white"
                  />
                </label>
              </div>

              <div className="grid gap-4 sm:grid-cols-2">
                <label className="block space-y-1">
                  <span className="font-medium text-slate-700 dark:text-slate-300">
                    Conversation Mode
                  </span>
                  <select
                    value={config.conversation_mode}
                    onChange={(e) =>
                      setConfig({
                        ...config,
                        conversation_mode: e.target.value as ConversationMode,
                      })
                    }
                    className="w-full rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-slate-900 focus:border-indigo-500 focus:outline-none dark:border-slate-700 dark:bg-slate-950 dark:text-white"
                  >
                    <option value="new_chat">new_chat (fresh thread)</option>
                    <option value="reuse">reuse (same thread)</option>
                  </select>
                </label>

                <label className="block space-y-1">
                  <span className="font-medium text-slate-700 dark:text-slate-300">
                    Target Site
                  </span>
                  <select
                    value={config.target_site ?? status?.target_site ?? "chatgpt"}
                    onChange={(e) =>
                      setConfig({
                        ...config,
                        target_site: e.target.value,
                      })
                    }
                    className="w-full rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-slate-900 focus:border-indigo-500 focus:outline-none dark:border-slate-700 dark:bg-slate-950 dark:text-white"
                  >
                    {Array.from(
                      new Set([
                        ...availableSites,
                        ...(config.target_site ? [config.target_site] : []),
                      ])
                    ).map((site) => (
                      <option key={site} value={site}>
                        {site === "chatgpt"
                          ? "chatgpt (chatgpt.com)"
                          : site === "gemini"
                            ? "gemini (gemini.google.com)"
                            : site === "mock"
                              ? "mock (local mock site)"
                              : site}
                      </option>
                    ))}
                  </select>
                </label>
              </div>

              <div className="grid gap-4 sm:grid-cols-2">
                <label className="block space-y-1">
                  <span className="font-medium text-slate-700 dark:text-slate-300">
                    Max Tool Result Chars
                  </span>
                  <input
                    type="number"
                    min={500}
                    max={200000}
                    step={500}
                    value={draftNumbers.max_tool_result_chars}
                    onChange={(e) =>
                      handleNumericChange(
                        "max_tool_result_chars",
                        e.target.value,
                        500,
                        200000
                      )
                    }
                    className="w-full rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-slate-900 focus:border-indigo-500 focus:outline-none dark:border-slate-700 dark:bg-slate-950 dark:text-white"
                  />
                </label>
              </div>

              <label className="flex cursor-pointer items-center justify-between rounded-xl border border-slate-200 bg-slate-50 px-4 py-3 dark:border-slate-800 dark:bg-slate-950">
                <div>
                  <div className="font-medium text-slate-800 dark:text-slate-200">
                    Log Full Flattened Prompts
                  </div>
                  <div className="text-[11px] text-slate-500 dark:text-slate-400">
                    Stores redacted full prompt text inside JSONL logs
                  </div>
                </div>
                <input
                  type="checkbox"
                  checked={config.log_full_prompts}
                  onChange={(e) =>
                    setConfig({
                      ...config,
                      log_full_prompts: e.target.checked,
                    })
                  }
                  className="h-4 w-4 rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
                />
              </label>

              <button
                type="submit"
                disabled={savingConfig}
                className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white shadow-sm hover:bg-indigo-500 disabled:opacity-50"
              >
                <Save className="h-3.5 w-3.5" aria-hidden="true" />
                {savingConfig ? "Saving..." : "Save Configuration"}
              </button>
            </form>
          )}
        </section>
      </div>
    </div>
  );
}
