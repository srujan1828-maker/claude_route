"use client";

import React from "react";
import type { BridgeState } from "@/lib/types";

interface StatusPillProps {
  bridgeState: BridgeState;
  paused?: boolean;
  size?: "sm" | "lg";
}

interface PillMeta {
  label: string;
  classes: string;
  dotClasses: string;
  pulse: boolean;
}

export function getStatusMeta(
  bridgeState: BridgeState,
  paused = false
): PillMeta {
  if (paused) {
    return {
      label: "Paused",
      classes:
        "bg-violet-50 text-violet-800 border-violet-200 dark:bg-violet-950/60 dark:text-violet-200 dark:border-violet-800",
      dotClasses: "bg-violet-500",
      pulse: false,
    };
  }

  switch (bridgeState) {
    case "ready":
      return {
        label: "Ready",
        classes:
          "bg-emerald-50 text-emerald-800 border-emerald-200 dark:bg-emerald-950/60 dark:text-emerald-200 dark:border-emerald-800",
        dotClasses: "bg-emerald-500",
        pulse: true,
      };
    case "logged_out":
      return {
        label: "Needs login",
        classes:
          "bg-amber-50 text-amber-800 border-amber-200 dark:bg-amber-950/60 dark:text-amber-200 dark:border-amber-800",
        dotClasses: "bg-amber-500",
        pulse: true,
      };
    case "captcha":
      return {
        label: "Captcha",
        classes:
          "bg-orange-50 text-orange-800 border-orange-200 dark:bg-orange-950/60 dark:text-orange-200 dark:border-orange-800",
        dotClasses: "bg-orange-500",
        pulse: true,
      };
    case "rate_limited":
      return {
        label: "Rate limited",
        classes:
          "bg-rose-50 text-rose-800 border-rose-200 dark:bg-rose-950/60 dark:text-rose-200 dark:border-rose-800",
        dotClasses: "bg-rose-500",
        pulse: true,
      };
    case "error":
      return {
        label: "Error",
        classes:
          "bg-red-50 text-red-800 border-red-200 dark:bg-red-950/60 dark:text-red-200 dark:border-red-800",
        dotClasses: "bg-red-500",
        pulse: false,
      };
    case "starting":
    default:
      return {
        label: "Starting",
        classes:
          "bg-sky-50 text-sky-800 border-sky-200 dark:bg-sky-950/60 dark:text-sky-200 dark:border-sky-800",
        dotClasses: "bg-sky-500",
        pulse: true,
      };
  }
}

export function StatusPill({
  bridgeState,
  paused = false,
  size = "sm",
}: StatusPillProps) {
  const meta = getStatusMeta(bridgeState, paused);
  const sizeClasses =
    size === "lg"
      ? "px-4 py-1.5 text-sm font-semibold gap-2.5"
      : "px-2.5 py-0.5 text-xs font-medium gap-1.5";
  const dotSize = size === "lg" ? "h-2.5 w-2.5" : "h-2 w-2";

  return (
    <span
      role="status"
      aria-label={`Bridge status: ${meta.label}`}
      className={`inline-flex items-center rounded-full border ${sizeClasses} ${meta.classes}`}
    >
      <span className="relative flex items-center justify-center">
        {meta.pulse && (
          <span
            className={`absolute inline-flex h-full w-full animate-ping rounded-full opacity-60 ${meta.dotClasses}`}
          />
        )}
        <span
          className={`relative inline-flex rounded-full ${dotSize} ${meta.dotClasses}`}
        />
      </span>
      <span>{meta.label}</span>
    </span>
  );
}
