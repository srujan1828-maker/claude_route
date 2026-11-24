"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  Check,
  Copy,
  KeyRound,
  PlayCircle,
  RefreshCw,
  Terminal,
} from "lucide-react";
import {
  fetchConnectionInfo,
  rotateAgentKey,
  runTestConnection,
} from "@/lib/api";
import type { ConnectionInfo, TestConnectionResult } from "@/lib/types";

interface ConnectTabProps {
  onError: (err: unknown) => void;
}

export function ConnectTab({ onError }: ConnectTabProps) {
  const [info, setInfo] = useState<ConnectionInfo | null>(null);
  const [loading, setLoading] = useState(true);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const [confirmRotate, setConfirmRotate] = useState(false);
  const [rotating, setRotating] = useState(false);
  const [rotatedKey, setRotatedKey] = useState<string | null>(null);

  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<TestConnectionResult | null>(
    null
  );

  const loadInfo = useCallback(async () => {
    setLoading(true);
    try {
      const data = await fetchConnectionInfo();
      setInfo(data);
    } catch (err) {
      onError(err);
    } finally {
      setLoading(false);
    }
  }, [onError]);

  useEffect(() => {
    void loadInfo();
  }, [loadInfo]);

  const copyText = async (id: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedId(id);
      setTimeout(() => setCopiedId(null), 1800);
    } catch {
      // Ignore clipboard permission errors
    }
  };

  const handleRotate = async () => {
    setRotating(true);
    try {
      const res = await rotateAgentKey();
      setRotatedKey(res.agent_api_key);
      setConfirmRotate(false);
      await loadInfo();
    } catch (err) {
      onError(err);
    } finally {
      setRotating(false);
    }
  };

  const handleTestConnection = async () => {
    setTesting(true);
    setTestResult(null);
    try {
      const res = await runTestConnection();
      setTestResult(res);
    } catch (err) {
      onError(err);
    } finally {
      setTesting(false);
    }
  };

  if (loading && !info) {
    return (
      <div className="space-y-4">
        <div className="h-36 animate-pulse rounded-2xl border border-slate-200 bg-white dark:border-slate-800 dark:bg-slate-900" />
        <div className="h-44 animate-pulse rounded-2xl border border-slate-200 bg-white dark:border-slate-800 dark:bg-slate-900" />
      </div>
    );
  }

  const baseUrl = info?.base_url || "http://localhost:8000";
  const model = info?.model || "web-bridge";
  const envLines =
    info?.env_lines ||
    [
      `export ANTHROPIC_BASE_URL="${baseUrl}"`,
      `export ANTHROPIC_AUTH_TOKEN="${rotatedKey || "<YOUR_AGENT_API_KEY>"}"`,
      `export ANTHROPIC_MODEL="${model}"`,
      `export ANTHROPIC_SMALL_FAST_MODEL="${model}"`,
    ].join("\n");

  const curlSnippet =
    info?.curl_example ||
    `curl -sS ${baseUrl}/v1/messages \\\n  -H "x-api-key: ${
      rotatedKey || "<YOUR_AGENT_API_KEY>"
    }" \\\n  -H "content-type: application/json" \\\n  -d '{"model":"${model}","max_tokens":256,"messages":[{"role":"user","content":"Reply with just OK"}]}'`;

  return (
    <div className="space-y-6">
      {/* Base URL & Action Header */}
      <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm dark:border-slate-800 dark:bg-slate-900">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <h2 className="text-sm font-semibold text-slate-900 dark:text-white">
              Agent Endpoint & Claude Code Setup
            </h2>
            <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
              Configure Claude Code or any Anthropic SDK client to route{" "}
              <code className="font-mono">/v1/messages</code> through WebChat
              Bridge.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={handleTestConnection}
              disabled={testing}
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3.5 py-2 text-xs font-semibold text-white shadow-sm transition hover:bg-indigo-500 disabled:opacity-50"
            >
              <PlayCircle className="h-4 w-4" aria-hidden="true" />
              {testing ? "Testing..." : "Test Connection"}
            </button>

            <button
              type="button"
              onClick={() => setConfirmRotate((v) => !v)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-amber-300 bg-amber-50 px-3.5 py-2 text-xs font-semibold text-amber-900 transition hover:bg-amber-100 dark:border-amber-800 dark:bg-amber-950/50 dark:text-amber-200 dark:hover:bg-amber-950"
            >
              <KeyRound className="h-4 w-4" aria-hidden="true" />
              Rotate Agent Key
            </button>

            <button
              type="button"
              onClick={() => void loadInfo()}
              aria-label="Refresh connection details"
              className="rounded-lg border border-slate-200 p-2 text-slate-600 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-800"
            >
              <RefreshCw className="h-4 w-4" aria-hidden="true" />
            </button>
          </div>
        </div>

        {/* Base URL box */}
        <div className="mt-4 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-slate-50 px-4 py-3 dark:border-slate-800 dark:bg-slate-950">
          <div className="text-xs">
            <span className="font-medium text-slate-500 dark:text-slate-400">
              Base URL:{" "}
            </span>
            <code className="font-mono font-semibold text-slate-900 dark:text-white">
              {baseUrl}
            </code>
          </div>
          <button
            type="button"
            onClick={() => void copyText("base_url", baseUrl)}
            className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200"
          >
            {copiedId === "base_url" ? (
              <>
                <Check className="h-3.5 w-3.5 text-emerald-500" aria-hidden="true" />
                Copied
              </>
            ) : (
              <>
                <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                Copy URL
              </>
            )}
          </button>
        </div>

        {/* Rotate Confirmation */}
        {confirmRotate && (
          <div className="mt-4 rounded-xl border border-amber-300 bg-amber-50 p-4 text-xs text-amber-950 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-100">
            <p className="font-semibold">Confirm Agent Key Rotation</p>
            <p className="mt-1 opacity-90">
              This immediately invalidates the previous{" "}
              <code className="font-mono">AGENT_API_KEY</code> for all connected
              agents and writes a new key to{" "}
              <code className="font-mono">agent_key.txt</code>.
            </p>
            <div className="mt-3 flex items-center gap-2">
              <button
                type="button"
                onClick={handleRotate}
                disabled={rotating}
                className="rounded-lg bg-amber-600 px-3 py-1.5 font-semibold text-white hover:bg-amber-500 disabled:opacity-50"
              >
                {rotating ? "Rotating..." : "Confirm Rotate Key"}
              </button>
              <button
                type="button"
                onClick={() => setConfirmRotate(false)}
                className="rounded-lg border border-amber-300 bg-white px-3 py-1.5 font-medium text-amber-900 hover:bg-amber-100 dark:border-amber-700 dark:bg-slate-900 dark:text-amber-200"
              >
                Cancel
              </button>
            </div>
          </div>
        )}

        {/* Newly Rotated Key Banner (shown once) */}
        {rotatedKey && (
          <div className="mt-4 rounded-xl border border-emerald-300 bg-emerald-50 p-4 text-xs text-emerald-950 dark:border-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-100">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <p className="font-semibold">
                  New Agent Key Generated (copy it now)
                </p>
                <p className="mt-1 font-mono text-sm font-bold break-all">
                  {rotatedKey}
                </p>
              </div>
              <button
                type="button"
                onClick={() => void copyText("rotated_key", rotatedKey)}
                className="inline-flex items-center gap-1 rounded-lg border border-emerald-400 bg-white px-3 py-1.5 font-semibold text-emerald-800 hover:bg-emerald-100 dark:border-emerald-700 dark:bg-slate-900 dark:text-emerald-200"
              >
                {copiedId === "rotated_key" ? (
                  <>
                    <Check className="h-3.5 w-3.5" aria-hidden="true" />
                    Copied
                  </>
                ) : (
                  <>
                    <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                    Copy New Key
                  </>
                )}
              </button>
            </div>
          </div>
        )}

        {/* Test Connection Output */}
        {testResult && (
          <div
            className={`mt-4 rounded-xl border p-4 text-xs ${
              testResult.ok
                ? "border-emerald-200 bg-emerald-50 text-emerald-900 dark:border-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-200"
                : "border-rose-200 bg-rose-50 text-rose-900 dark:border-rose-800 dark:bg-rose-950/40 dark:text-rose-200"
            }`}
          >
            <div className="flex items-center justify-between font-semibold">
              <span>
                {testResult.ok
                  ? "End-to-end test succeeded"
                  : "End-to-end test failed"}
              </span>
              <span className="font-mono tabular-nums">
                {testResult.latency_ms} ms
              </span>
            </div>
            {testResult.ok ? (
              <p className="mt-1.5 font-mono">
                Reply: <span className="font-semibold">{testResult.reply}</span>{" "}
                ({testResult.model} / {testResult.stop_reason})
              </p>
            ) : (
              <p className="mt-1.5 font-mono">{testResult.error}</p>
            )}
          </div>
        )}
      </div>

      {/* Claude Code Environment Variables */}
      <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm dark:border-slate-800 dark:bg-slate-900">
        <div className="mb-3 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Terminal className="h-4 w-4 text-indigo-500" aria-hidden="true" />
            <h3 className="text-sm font-semibold text-slate-900 dark:text-white">
              Claude Code Environment Lines
            </h3>
          </div>
          <button
            type="button"
            onClick={() => void copyText("env_lines", envLines)}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200"
          >
            {copiedId === "env_lines" ? (
              <>
                <Check className="h-3.5 w-3.5 text-emerald-500" aria-hidden="true" />
                Copied
              </>
            ) : (
              <>
                <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                Copy Env Lines
              </>
            )}
          </button>
        </div>
        <pre className="overflow-x-auto rounded-xl border border-slate-200 bg-slate-950 p-4 font-mono text-xs text-slate-100 dark:border-slate-800">
          {envLines}
        </pre>
      </div>

      {/* curl Test Snippet */}
      <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm dark:border-slate-800 dark:bg-slate-900">
        <div className="mb-3 flex items-center justify-between">
          <h3 className="text-sm font-semibold text-slate-900 dark:text-white">
            cURL Verification Snippet
          </h3>
          <button
            type="button"
            onClick={() => void copyText("curl_snippet", curlSnippet)}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200"
          >
            {copiedId === "curl_snippet" ? (
              <>
                <Check className="h-3.5 w-3.5 text-emerald-500" aria-hidden="true" />
                Copied
              </>
            ) : (
              <>
                <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                Copy cURL
              </>
            )}
          </button>
        </div>
        <pre className="overflow-x-auto rounded-xl border border-slate-200 bg-slate-950 p-4 font-mono text-xs text-slate-100 dark:border-slate-800">
          {curlSnippet}
        </pre>
      </div>
    </div>
  );
}
