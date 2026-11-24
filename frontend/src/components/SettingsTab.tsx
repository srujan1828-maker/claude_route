"use client";

import React from "react";
import { Cloud, ExternalLink, HardDrive, ShieldCheck } from "lucide-react";
import type { AdminStatus } from "@/lib/types";

interface SettingsTabProps {
  status: AdminStatus | null;
}

export function SettingsTab({ status }: SettingsTabProps) {
  const driveSync = status?.drive_sync;
  const driveUrl = driveSync?.file_id
    ? `https://drive.google.com/file/d/${driveSync.file_id}/view`
    : driveSync?.target_url || null;

  return (
    <div className="space-y-6">
      {/* Storage & Sync Settings */}
      <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm dark:border-slate-800 dark:bg-slate-900">
        <div className="mb-4 flex items-center gap-2">
          <HardDrive className="h-4 w-4 text-indigo-500" aria-hidden="true" />
          <h2 className="text-sm font-semibold text-slate-900 dark:text-white">
            Storage Backend & Google Drive Sync
          </h2>
        </div>

        <dl className="grid gap-4 text-xs sm:grid-cols-2 lg:grid-cols-4">
          <div className="rounded-xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-slate-950">
            <dt className="text-slate-500 dark:text-slate-400">Backend</dt>
            <dd className="mt-1 font-mono text-sm font-semibold capitalize text-slate-900 dark:text-white">
              {driveSync?.backend ?? "unknown"}
            </dd>
          </div>

          <div className="rounded-xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-slate-950">
            <dt className="text-slate-500 dark:text-slate-400">Sync Status</dt>
            <dd className="mt-1 font-mono text-sm font-semibold text-slate-900 dark:text-white">
              {driveSync?.last_sync_status ?? "idle"}
              {driveSync?.dirty ? " (pending)" : ""}
            </dd>
          </div>

          <div className="rounded-xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-slate-950">
            <dt className="text-slate-500 dark:text-slate-400">Last Synced</dt>
            <dd className="mt-1 font-mono text-xs font-medium text-slate-900 dark:text-white">
              {driveSync?.last_sync_at || "Never"}
            </dd>
          </div>

          <div className="rounded-xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-slate-950">
            <dt className="text-slate-500 dark:text-slate-400">File ID</dt>
            <dd className="mt-1 truncate font-mono text-xs text-slate-900 dark:text-white">
              {driveSync?.file_id || "Local only"}
            </dd>
          </div>
        </dl>

        {driveUrl && (
          <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-indigo-200 bg-indigo-50/70 px-4 py-3 text-xs dark:border-indigo-900 dark:bg-indigo-950/30">
            <div className="flex items-center gap-2 text-indigo-950 dark:text-indigo-200">
              <Cloud className="h-4 w-4 text-indigo-500" aria-hidden="true" />
              <span>Single-file Drive log is synced in place.</span>
            </div>
            <a
              href={driveUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1.5 font-semibold text-indigo-600 hover:underline dark:text-indigo-400"
            >
              Open in Google Drive
              <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
            </a>
          </div>
        )}

        {driveSync?.last_error && (
          <div className="mt-4 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-800 dark:border-rose-900 dark:bg-rose-950/40 dark:text-rose-200">
            <strong>Last sync error:</strong> {driveSync.last_error}
          </div>
        )}
      </section>

      {/* Safety & Compliance Notice */}
      <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm dark:border-slate-800 dark:bg-slate-900">
        <div className="mb-3 flex items-center gap-2">
          <ShieldCheck className="h-4 w-4 text-emerald-500" aria-hidden="true" />
          <h2 className="text-sm font-semibold text-slate-900 dark:text-white">
            Safety, Security & Terms Notice
          </h2>
        </div>

        <div className="space-y-2.5 text-xs leading-relaxed text-slate-600 dark:text-slate-300">
          <p>
            <strong>Intended Use:</strong> WebChat Bridge is designed for
            personal experimentation, local mock testing, and small-scale
            single-user automation. Automating consumer chat websites may
            conflict with third-party Terms of Service. For production or
            commercial workloads, use the official Anthropic or provider API
            directly.
          </p>
          <p>
            <strong>No Bot-Evasion or Captcha Bypass:</strong> This bridge never
            solves captchas, spoofs browser fingerprints, or bypasses login
            gates. Whenever authentication or a human verification challenge is
            detected, the queue automatically pauses until you resolve it
            manually via SSH-tunneled noVNC.
          </p>
          <p>
            <strong>Credential Isolation:</strong> Your{" "}
            <code className="font-mono">BACKEND_ADMIN_KEY</code> stays strictly
            on the Next.js server and is never transmitted to the browser. Agent
            logs automatically redact common API keys, Bearer tokens, and{" "}
            <code className="font-mono">.env</code> secrets before persistence.
          </p>
        </div>
      </section>
    </div>
  );
}
