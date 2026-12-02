"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  ArrowDown,
  ArrowUp,
  CheckCircle2,
  Cpu,
  KeyRound,
  Plus,
  RefreshCw,
  RotateCcw,
  Trash2,
  Zap,
} from "lucide-react";
import {
  createProvider,
  deleteProvider,
  fetchProviders,
  reorderProviders,
  resetProvider,
  testProvider,
  updateProvider,
  updateRuntimeConfig,
} from "@/lib/api";
import type {
  ProviderConfigView,
  ProviderKind,
  ProviderPreset,
  ProviderPresetMeta,
} from "@/lib/types";

interface ProvidersTabProps {
  onError: (err: unknown) => void;
}

const STATUS_BADGE: Record<string, string> = {
  ready:
    "border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-300",
  cooldown:
    "border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-800 dark:bg-amber-950/60 dark:text-amber-300",
  exhausted:
    "border-rose-200 bg-rose-50 text-rose-700 dark:border-rose-800 dark:bg-rose-950/60 dark:text-rose-300",
  disabled:
    "border-slate-200 bg-slate-100 text-slate-600 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-400",
  error:
    "border-rose-200 bg-rose-50 text-rose-700 dark:border-rose-800 dark:bg-rose-950/60 dark:text-rose-300",
};

const PRESET_ORDER: ProviderPreset[] = [
  "nvidia",
  "grok",
  "gemini",
  "deepseek",
  "groq",
  "openrouter",
  "openai",
  "anthropic",
  "mistral",
  "together",
  "fireworks",
  "cerebras",
  "perplexity",
  "ollama",
  "custom",
  "webchat",
];

function formatNum(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`;
  return String(n);
}

export function ProvidersTab({ onError }: ProvidersTabProps) {
  const [providers, setProviders] = useState<ProviderConfigView[]>([]);
  const [presets, setPresets] = useState<Record<string, ProviderPresetMeta>>({});
  const [autoFailover, setAutoFailover] = useState(true);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<{
    type: "ok" | "err";
    text: string;
  } | null>(null);

  // Add Provider Form
  const [preset, setPreset] = useState<ProviderPreset>("nvidia");
  const [name, setName] = useState("NVIDIA NIM");
  const [kind, setKind] = useState<ProviderKind>("openai_compatible");
  const [baseUrl, setBaseUrl] = useState("https://integrate.api.nvidia.com/v1");
  const [model, setModel] = useState("nvidia/nemotron-3.5-lightning-30b-a3b");
  const [apiKey, setApiKey] = useState("");
  const [tokenLimit, setTokenLimit] = useState("0");
  const [creating, setCreating] = useState(false);

  // Inline edit drawer state for name / base_url / key / token limit / model
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [editBaseUrl, setEditBaseUrl] = useState("");
  const [editKey, setEditKey] = useState("");
  const [editModel, setEditModel] = useState("");
  const [editLimit, setEditLimit] = useState("0");

  const load = useCallback(
    async (opts?: { silent?: boolean }) => {
      if (!opts?.silent) setLoading(true);
      try {
        const res = await fetchProviders();
        setProviders(res.providers);
        setPresets(res.presets || {});
        setAutoFailover(Boolean(res.auto_failover));
      } catch (err) {
        onError(err);
      } finally {
        if (!opts?.silent) setLoading(false);
      }
    },
    [onError]
  );

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    const refreshEvents = new Set([
      "providers_updated",
      "provider_exhausted",
      "provider_switched",
      "job_finished",
      "config_updated",
    ]);
    const es = new EventSource("/api/bridge/events");
    const onPayload = (raw: string) => {
      try {
        const parsed = JSON.parse(raw) as { type?: string };
        if (parsed?.type && refreshEvents.has(parsed.type)) {
          void load({ silent: true });
        }
      } catch {
        // Ignore keepalive frames
      }
    };
    es.addEventListener("bridge_event", (ev) => {
      if (ev instanceof MessageEvent && typeof ev.data === "string") {
        onPayload(ev.data);
      }
    });
    es.onmessage = (ev) => {
      if (typeof ev.data === "string") onPayload(ev.data);
    };

    const timer = setInterval(() => {
      void load({ silent: true });
    }, 8000);

    return () => {
      clearInterval(timer);
      es.close();
    };
  }, [load]);

  const applyPreset = (p: ProviderPreset) => {
    setPreset(p);
    const meta = presets[p];
    if (meta) {
      setName(meta.label);
      setKind(meta.kind);
      setBaseUrl(meta.base_url);
      setModel(meta.default_model);
    }
  };

  const handleToggleAutoFailover = async (nextVal: boolean) => {
    setAutoFailover(nextVal);
    try {
      await updateRuntimeConfig({ auto_failover: nextVal });
      setFeedback({
        type: "ok",
        text: nextVal
          ? "Automatic token-limit failover enabled."
          : "Automatic failover disabled.",
      });
    } catch (err) {
      onError(err);
      setAutoFailover(!nextVal);
    }
  };

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;
    setCreating(true);
    setFeedback(null);
    try {
      const limitVal = Math.max(0, Number.parseInt(tokenLimit || "0", 10) || 0);
      await createProvider({
        name: name.trim(),
        preset,
        kind,
        base_url: baseUrl.trim(),
        model: model.trim(),
        api_key: apiKey.trim(),
        enabled: true,
        token_limit: limitVal,
      });
      setApiKey("");
      setFeedback({ type: "ok", text: `Added provider "${name.trim()}" to failover chain.` });
      await load();
    } catch (err) {
      onError(err);
      setFeedback({
        type: "err",
        text: err instanceof Error ? err.message : "Failed to add provider",
      });
    } finally {
      setCreating(false);
    }
  };

  const handleMove = async (index: number, delta: -1 | 1) => {
    const targetIdx = index + delta;
    if (targetIdx < 0 || targetIdx >= providers.length) return;
    const ids = providers.map((p) => p.id);
    const [moved] = ids.splice(index, 1);
    ids.splice(targetIdx, 0, moved);
    setBusyId(moved);
    try {
      const res = await reorderProviders(ids);
      setProviders(res.providers);
    } catch (err) {
      onError(err);
      setFeedback({
        type: "err",
        text: err instanceof Error ? err.message : "Failed to reorder providers",
      });
    } finally {
      setBusyId(null);
    }
  };

  const handleToggleEnabled = async (prov: ProviderConfigView) => {
    setBusyId(prov.id);
    try {
      await updateProvider(prov.id, { enabled: !prov.enabled });
      await load({ silent: true });
    } catch (err) {
      onError(err);
      setFeedback({
        type: "err",
        text: err instanceof Error ? err.message : "Failed to update provider",
      });
    } finally {
      setBusyId(null);
    }
  };

  const handleReset = async (prov: ProviderConfigView) => {
    setBusyId(prov.id);
    setFeedback(null);
    try {
      await resetProvider(prov.id);
      setFeedback({ type: "ok", text: `Reset token usage and cooldown for ${prov.name}.` });
      await load({ silent: true });
    } catch (err) {
      onError(err);
      setFeedback({
        type: "err",
        text: err instanceof Error ? err.message : "Failed to reset provider",
      });
    } finally {
      setBusyId(null);
    }
  };

  const handleTest = async (prov: ProviderConfigView) => {
    setBusyId(prov.id);
    setFeedback(null);
    try {
      const res = await testProvider(prov.id);
      if (res.ok) {
        setFeedback({
          type: "ok",
          text: `${prov.name} verified (${res.model || res.bridge_state || "ok"}): ${res.reply || "Ready"}`,
        });
      } else {
        setFeedback({
          type: "err",
          text: `${prov.name} test failed: ${res.error || res.last_error || res.bridge_state || "Unavailable"}`,
        });
      }
    } catch (err) {
      onError(err);
      setFeedback({
        type: "err",
        text: err instanceof Error ? err.message : "Test failed",
      });
    } finally {
      setBusyId(null);
    }
  };

  const handleDelete = async (prov: ProviderConfigView) => {
    setBusyId(prov.id);
    try {
      await deleteProvider(prov.id);
      setFeedback({ type: "ok", text: `Removed provider ${prov.name}.` });
      await load({ silent: true });
    } catch (err) {
      onError(err);
      setFeedback({
        type: "err",
        text: err instanceof Error ? err.message : "Failed to remove provider",
      });
    } finally {
      setBusyId(null);
    }
  };

  const handleSaveEdit = async (prov: ProviderConfigView) => {
    if (!editName.trim()) {
      setFeedback({ type: "err", text: "Provider display name cannot be empty." });
      return;
    }
    setBusyId(prov.id);
    setFeedback(null);
    try {
      const limitVal = Math.max(0, Number.parseInt(editLimit || "0", 10) || 0);
      await updateProvider(prov.id, {
        name: editName.trim(),
        ...(prov.kind !== "webchat" ? { base_url: editBaseUrl.trim() } : {}),
        model: editModel.trim(),
        token_limit: limitVal,
        ...(editKey.trim() ? { api_key: editKey.trim() } : {}),
      });
      setEditingId(null);
      setEditKey("");
      setFeedback({ type: "ok", text: "Provider settings updated." });
      await load({ silent: true });
    } catch (err) {
      onError(err);
      setFeedback({
        type: "err",
        text: err instanceof Error ? err.message : "Failed to save provider settings",
      });
    } finally {
      setBusyId(null);
    }
  };

  const activeCandidates = providers.filter((p) => p.status === "ready");
  const currentMeta = presets[preset];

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

      {/* Failover Summary & Chain */}
      <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm dark:border-slate-800 dark:bg-slate-900">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div>
            <div className="flex items-center gap-2">
              <Zap className="h-4 w-4 text-indigo-500" aria-hidden="true" />
              <h2 className="text-sm font-semibold text-slate-900 dark:text-white">
                Multi-AI Failover Chain
              </h2>
            </div>
            <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
              Requests run on Priority #1. When its token budget finishes or returns quota/rate-limit (429/402), work automatically shifts to the next provider with shared Obsidian Brain context.
            </p>
          </div>

          <div className="flex items-center gap-3">
            <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs font-medium text-slate-700 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-200">
              <input
                type="checkbox"
                checked={autoFailover}
                onChange={(e) => void handleToggleAutoFailover(e.target.checked)}
                className="h-3.5 w-3.5 rounded text-indigo-600"
              />
              Auto-Failover Enabled
            </label>
            <button
              type="button"
              onClick={() => void load()}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200"
            >
              <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
              Refresh
            </button>
          </div>
        </div>

        {/* Active Chain Breadcrumb */}
        <div className="mt-4 flex flex-wrap items-center gap-2 rounded-xl border border-slate-200 bg-slate-50 px-4 py-3 text-xs dark:border-slate-800 dark:bg-slate-950">
          <span className="font-semibold text-slate-500 dark:text-slate-400">
            Active route:
          </span>
          {activeCandidates.length === 0 ? (
            <span className="text-rose-600 dark:text-rose-400">
              No ready providers — enable, add a key, or reset an exhausted provider below.
            </span>
          ) : (
            activeCandidates.map((p, i) => (
              <React.Fragment key={p.id}>
                {i > 0 && <span className="text-slate-400">→</span>}
                <span
                  className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 font-medium ${
                    i === 0
                      ? "border-indigo-300 bg-indigo-50 text-indigo-700 dark:border-indigo-700 dark:bg-indigo-950/60 dark:text-indigo-200"
                      : "border-slate-200 bg-white text-slate-700 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-300"
                  }`}
                >
                  <span>#{i + 1}</span>
                  <span>{p.name}</span>
                  <span className="font-mono text-[10px] opacity-75">
                    ({p.model})
                  </span>
                </span>
              </React.Fragment>
            ))
          )}
        </div>

        {/* Providers List */}
        <div className="mt-5 space-y-3">
          {loading ? (
            <div className="h-24 animate-pulse rounded-xl bg-slate-100 dark:bg-slate-800" />
          ) : (
            providers.map((prov, index) => {
              const pct =
                prov.token_limit > 0
                  ? Math.min(
                      100,
                      Math.round((prov.total_tokens_used / prov.token_limit) * 100)
                    )
                  : null;
              const isEditing = editingId === prov.id;

              return (
                <div
                  key={prov.id}
                  className="rounded-xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-950/60"
                >
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="min-w-0 flex-1 space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="inline-flex h-5 min-w-5 items-center justify-center rounded bg-slate-200 px-1.5 font-mono text-[11px] font-bold text-slate-700 dark:bg-slate-800 dark:text-slate-200">
                          {index + 1}
                        </span>
                        <span className="text-sm font-semibold text-slate-900 dark:text-white">
                          {prov.name}
                        </span>
                        <span className="rounded-md bg-slate-100 px-2 py-0.5 font-mono text-[11px] text-slate-600 dark:bg-slate-800 dark:text-slate-300">
                          {prov.preset} · {prov.model}
                        </span>
                        <span
                          className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase ${
                            STATUS_BADGE[prov.status] || STATUS_BADGE.disabled
                          }`}
                        >
                          {prov.status}
                        </span>
                        {prov.has_api_key && (
                          <span className="inline-flex items-center gap-1 font-mono text-[11px] text-slate-500 dark:text-slate-400">
                            <KeyRound className="h-3 w-3" aria-hidden="true" />
                            {prov.api_key_masked}
                          </span>
                        )}
                      </div>

                      <div className="flex flex-wrap items-center gap-4 text-[11px] text-slate-500 dark:text-slate-400">
                        <span>Requests: {prov.requests_count}</span>
                        <span>
                          Tokens used:{" "}
                          <strong className="font-mono text-slate-800 dark:text-slate-200">
                            {formatNum(prov.total_tokens_used)}
                          </strong>
                          {prov.token_limit > 0
                            ? ` / ${formatNum(prov.token_limit)} (${pct}%)`
                            : " (auto quota detection)"}
                        </span>
                        {prov.base_url && (
                          <span className="truncate font-mono">{prov.base_url}</span>
                        )}
                      </div>

                      {pct !== null && (
                        <div className="mt-1.5 h-1.5 w-full max-w-md overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
                          <div
                            className={`h-full transition-all ${
                              pct >= 95
                                ? "bg-rose-500"
                                : pct >= 75
                                  ? "bg-amber-500"
                                  : "bg-indigo-500"
                            }`}
                            style={{ width: `${pct}%` }}
                          />
                        </div>
                      )}

                      {prov.last_error && (
                        <p className="mt-1 text-[11px] text-rose-600 dark:text-rose-400">
                          Last error: {prov.last_error}
                        </p>
                      )}
                    </div>

                    <div className="flex flex-wrap items-center gap-1.5">
                      <button
                        type="button"
                        aria-label="Move priority up"
                        disabled={index === 0 || busyId !== null}
                        onClick={() => void handleMove(index, -1)}
                        className="rounded-lg border border-slate-200 p-1.5 text-slate-600 hover:bg-slate-100 disabled:opacity-35 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-800"
                      >
                        <ArrowUp className="h-3.5 w-3.5" aria-hidden="true" />
                      </button>
                      <button
                        type="button"
                        aria-label="Move priority down"
                        disabled={index === providers.length - 1 || busyId !== null}
                        onClick={() => void handleMove(index, 1)}
                        className="rounded-lg border border-slate-200 p-1.5 text-slate-600 hover:bg-slate-100 disabled:opacity-35 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-800"
                      >
                        <ArrowDown className="h-3.5 w-3.5" aria-hidden="true" />
                      </button>
                      <button
                        type="button"
                        disabled={busyId !== null}
                        onClick={() => void handleTest(prov)}
                        className="rounded-lg border border-slate-200 px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
                      >
                        Test
                      </button>
                      <button
                        type="button"
                        disabled={busyId !== null}
                        onClick={() => {
                          if (isEditing) {
                            setEditingId(null);
                          } else {
                            setEditingId(prov.id);
                            setEditName(prov.name);
                            setEditBaseUrl(prov.base_url);
                            setEditModel(prov.model);
                            setEditLimit(String(prov.token_limit));
                            setEditKey("");
                          }
                        }}
                        className="rounded-lg border border-slate-200 px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
                      >
                        {isEditing ? "Close" : "Edit"}
                      </button>
                      <button
                        type="button"
                        disabled={busyId !== null}
                        onClick={() => void handleReset(prov)}
                        title="Reset token counter and clear cooldown"
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
                      >
                        <RotateCcw className="h-3 w-3" aria-hidden="true" />
                        Reset
                      </button>
                      <button
                        type="button"
                        disabled={busyId !== null}
                        onClick={() => void handleToggleEnabled(prov)}
                        className={`rounded-lg border px-2.5 py-1 text-[11px] font-medium ${
                          prov.enabled
                            ? "border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-300"
                            : "border-slate-200 bg-slate-100 text-slate-600 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-400"
                        }`}
                      >
                        {prov.enabled ? "Enabled" : "Disabled"}
                      </button>
                      {prov.id !== "webchat-bridge" && (
                        <button
                          type="button"
                          aria-label={`Delete ${prov.name}`}
                          disabled={busyId !== null}
                          onClick={() => void handleDelete(prov)}
                          className="rounded-lg border border-rose-200 p-1.5 text-rose-600 hover:bg-rose-50 dark:border-rose-900 dark:text-rose-400 dark:hover:bg-rose-950/40"
                        >
                          <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                        </button>
                      )}
                    </div>
                  </div>

                  {isEditing && (
                    <div className="mt-3 grid gap-3 border-t border-slate-200 pt-3 text-xs sm:grid-cols-2 lg:grid-cols-3 dark:border-slate-800">
                      <label className="space-y-1">
                        <span className="text-[11px] text-slate-500">Display Name</span>
                        <input
                          type="text"
                          value={editName}
                          onChange={(e) => setEditName(e.target.value)}
                          className="w-full rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-xs dark:border-slate-700 dark:bg-slate-900"
                        />
                      </label>
                      <label className="space-y-1">
                        <span className="text-[11px] text-slate-500">Base URL</span>
                        <input
                          type="text"
                          value={editBaseUrl}
                          disabled={prov.kind === "webchat"}
                          onChange={(e) => setEditBaseUrl(e.target.value)}
                          className="w-full rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 font-mono text-xs disabled:opacity-50 dark:border-slate-700 dark:bg-slate-900"
                        />
                      </label>
                      <label className="space-y-1">
                        <span className="text-[11px] text-slate-500">Model</span>
                        <input
                          type="text"
                          value={editModel}
                          onChange={(e) => setEditModel(e.target.value)}
                          className="w-full rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 font-mono text-xs dark:border-slate-700 dark:bg-slate-900"
                        />
                      </label>
                      <label className="space-y-1">
                        <span className="text-[11px] text-slate-500">
                          Token Limit (0 = auto)
                        </span>
                        <input
                          type="number"
                          min={0}
                          value={editLimit}
                          onChange={(e) => setEditLimit(e.target.value)}
                          className="w-full rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 font-mono text-xs dark:border-slate-700 dark:bg-slate-900"
                        />
                      </label>
                      <label className="space-y-1">
                        <span className="text-[11px] text-slate-500">
                          New API Key (leave blank to keep)
                        </span>
                        <input
                          type="password"
                          value={editKey}
                          disabled={prov.kind === "webchat"}
                          placeholder={
                            prov.kind === "webchat"
                              ? "Not required"
                              : prov.api_key_masked || "Enter API key"
                          }
                          onChange={(e) => setEditKey(e.target.value)}
                          className="w-full rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 font-mono text-xs disabled:opacity-50 dark:border-slate-700 dark:bg-slate-900"
                        />
                      </label>
                      <div className="flex items-end">
                        <button
                          type="button"
                          onClick={() => void handleSaveEdit(prov)}
                          className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-indigo-500"
                        >
                          <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
                          Save Changes
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              );
            })
          )}
        </div>
      </section>

      {/* Add New AI Provider */}
      <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm dark:border-slate-800 dark:bg-slate-900">
        <div className="mb-4 flex items-center gap-2">
          <Cpu className="h-4 w-4 text-indigo-500" aria-hidden="true" />
          <h2 className="text-sm font-semibold text-slate-900 dark:text-white">
            Add AI Provider API (NVIDIA NIM R1, Grok, Gemini, DeepSeek, Groq, OpenRouter &amp; More)
          </h2>
        </div>

        {/* Preset Quick Selector */}
        <div className="mb-4 flex flex-wrap gap-2">
          {PRESET_ORDER.map((pKey) => {
            const meta = presets[pKey];
            const active = preset === pKey;
            return (
              <button
                key={pKey}
                type="button"
                onClick={() => applyPreset(pKey)}
                className={`rounded-lg border px-3 py-1.5 text-xs font-medium transition ${
                  active
                    ? "border-indigo-500 bg-indigo-50 text-indigo-700 dark:border-indigo-500 dark:bg-indigo-950/70 dark:text-indigo-200"
                    : "border-slate-200 bg-slate-50 text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-300"
                }`}
              >
                {meta?.label || pKey}
              </button>
            );
          })}
        </div>

        <form onSubmit={handleCreate} className="grid gap-4 text-xs sm:grid-cols-2 lg:grid-cols-3">
          <label className="space-y-1">
            <span className="font-medium text-slate-700 dark:text-slate-300">
              Display Name
            </span>
            <input
              type="text"
              required
              value={name}
              onChange={(e) => setName(e.target.value)}
              className="w-full rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-slate-900 dark:border-slate-700 dark:bg-slate-950 dark:text-white"
            />
          </label>

          <label className="space-y-1">
            <span className="font-medium text-slate-700 dark:text-slate-300">
              Model ID
            </span>
            <input
              type="text"
              value={model}
              onChange={(e) => setModel(e.target.value)}
              placeholder={currentMeta?.default_model || "model-id"}
              list="suggested-models"
              className="w-full rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-slate-900 dark:border-slate-700 dark:bg-slate-950 dark:text-white"
            />
            <datalist id="suggested-models">
              {(currentMeta?.suggested_models || []).map((m) => (
                <option key={m} value={m} />
              ))}
            </datalist>
            {(currentMeta?.suggested_models || []).length > 0 && (
              <div className="flex flex-wrap gap-1 pt-1">
                {currentMeta.suggested_models.map((m) => (
                  <button
                    key={m}
                    type="button"
                    onClick={() => setModel(m)}
                    className={`rounded border px-1.5 py-0.5 font-mono text-[10px] ${
                      model === m
                        ? "border-indigo-500 bg-indigo-50 text-indigo-700 dark:bg-indigo-950/60 dark:text-indigo-200"
                        : "border-slate-200 bg-slate-100 text-slate-600 hover:bg-slate-200 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-300"
                    }`}
                  >
                    {m}
                  </button>
                ))}
              </div>
            )}
          </label>

          <label className="space-y-1">
            <span className="font-medium text-slate-700 dark:text-slate-300">
              API Key
            </span>
            <input
              type="password"
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder={
                preset === "webchat"
                  ? "Not required for browser bridge"
                  : "Paste provider API key (stored locally, never logged)"
              }
              disabled={preset === "webchat"}
              className="w-full rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-slate-900 disabled:opacity-50 dark:border-slate-700 dark:bg-slate-950 dark:text-white"
            />
          </label>

          <label className="space-y-1">
            <span className="font-medium text-slate-700 dark:text-slate-300">
              Base URL
            </span>
            <input
              type="text"
              value={baseUrl}
              onChange={(e) => setBaseUrl(e.target.value)}
              disabled={preset === "webchat"}
              className="w-full rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-slate-900 disabled:opacity-50 dark:border-slate-700 dark:bg-slate-950 dark:text-white"
            />
          </label>

          <label className="space-y-1">
            <span className="font-medium text-slate-700 dark:text-slate-300">
              Token Budget Limit (0 = shift on API 429/402)
            </span>
            <input
              type="number"
              min={0}
              step={1000}
              value={tokenLimit}
              onChange={(e) => setTokenLimit(e.target.value)}
              className="w-full rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-slate-900 dark:border-slate-700 dark:bg-slate-950 dark:text-white"
            />
          </label>

          <div className="flex items-end">
            <button
              type="submit"
              disabled={creating}
              className="inline-flex w-full items-center justify-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white shadow-sm hover:bg-indigo-500 disabled:opacity-50"
            >
              <Plus className="h-4 w-4" aria-hidden="true" />
              {creating ? "Adding..." : "Add Provider"}
            </button>
          </div>
        </form>
      </section>
    </div>
  );
}
