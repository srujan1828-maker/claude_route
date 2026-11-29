import type {
  AdminStatus,
  ConnectionInfo,
  LogRecord,
  PaginatedRequests,
  RuntimeConfig,
  SitesResponse,
  StatsResponse,
  TestConnectionResult,
} from "./types";

export class BridgeApiError extends Error {
  status: number;
  offline: boolean;
  unauthorized: boolean;

  constructor(
    message: string,
    options: { status: number; offline?: boolean; unauthorized?: boolean }
  ) {
    super(message);
    this.name = "BridgeApiError";
    this.status = options.status;
    this.offline = Boolean(options.offline);
    this.unauthorized = Boolean(options.unauthorized);
  }
}

async function parseErrorMessage(res: Response): Promise<{
  message: string;
  offline: boolean;
}> {
  try {
    const data = (await res.json()) as {
      error?: string | { message?: string };
      message?: string;
      detail?: string;
      offline?: boolean;
    };
    const msg =
      typeof data.error === "string"
        ? data.error
        : data.error?.message ||
          data.detail ||
          data.message ||
          `HTTP ${res.status}`;
    return { message: msg, offline: Boolean(data.offline) || res.status === 502 };
  } catch {
    return {
      message: res.statusText || `HTTP ${res.status}`,
      offline: res.status === 502,
    };
  }
}

export async function bridgeFetch<T>(
  path: string,
  init?: RequestInit
): Promise<T> {
  const cleanPath = path.replace(/^\/+/, "");
  let res: Response;
  try {
    res = await fetch(`/api/bridge/${cleanPath}`, {
      ...init,
      cache: "no-store",
    });
  } catch {
    throw new BridgeApiError("Backend offline or unreachable", {
      status: 502,
      offline: true,
    });
  }

  if (res.status === 401) {
    throw new BridgeApiError("Session expired", {
      status: 401,
      unauthorized: true,
    });
  }

  if (!res.ok) {
    const { message, offline } = await parseErrorMessage(res);
    throw new BridgeApiError(message, { status: res.status, offline });
  }

  return (await res.json()) as T;
}

export async function fetchStatus(): Promise<AdminStatus> {
  return bridgeFetch<AdminStatus>("status");
}

export async function fetchStats(): Promise<StatsResponse> {
  return bridgeFetch<StatsResponse>("stats");
}

export async function fetchRequests(params: {
  limit?: number;
  cursor?: string | null;
  status?: string;
  q?: string;
}): Promise<PaginatedRequests> {
  const sp = new URLSearchParams();
  if (params.limit) sp.set("limit", String(params.limit));
  if (params.cursor) sp.set("cursor", params.cursor);
  if (params.status && params.status !== "all") sp.set("status", params.status);
  if (params.q && params.q.trim()) sp.set("q", params.q.trim());
  const qs = sp.toString();
  return bridgeFetch<PaginatedRequests>(qs ? `requests?${qs}` : "requests");
}

export async function fetchRequestDetail(
  id: string,
  signal?: AbortSignal
): Promise<LogRecord> {
  return bridgeFetch<LogRecord>(`requests/${encodeURIComponent(id)}`, {
    signal,
  });
}

export async function fetchConnectionInfo(): Promise<ConnectionInfo> {
  return bridgeFetch<ConnectionInfo>("connection");
}

export async function rotateAgentKey(): Promise<{ agent_api_key: string }> {
  return bridgeFetch<{ agent_api_key: string }>("keys/rotate-agent", {
    method: "POST",
  });
}

export async function runTestConnection(): Promise<TestConnectionResult> {
  let res: Response;
  try {
    res = await fetch("/api/test-connection", {
      method: "POST",
      cache: "no-store",
    });
  } catch {
    return {
      ok: false,
      latency_ms: 0,
      error: "Network error reaching test endpoint",
      offline: true,
    };
  }

  if (res.status === 401) {
    throw new BridgeApiError("Session expired", {
      status: 401,
      unauthorized: true,
    });
  }

  const data = (await res.json().catch(() => null)) as TestConnectionResult | null;
  if (!data) {
    return {
      ok: false,
      latency_ms: 0,
      error: `HTTP ${res.status}`,
      offline: res.status === 502,
    };
  }
  return data;
}

export async function fetchRuntimeConfig(): Promise<RuntimeConfig> {
  return bridgeFetch<RuntimeConfig>("config");
}

export async function fetchSites(): Promise<SitesResponse> {
  return bridgeFetch<SitesResponse>("sites");
}

export async function updateRuntimeConfig(
  patch: Partial<RuntimeConfig>
): Promise<RuntimeConfig> {
  return bridgeFetch<RuntimeConfig>("config", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
}

export async function pauseQueue(): Promise<{ paused: boolean }> {
  return bridgeFetch<{ paused: boolean }>("pause", { method: "POST" });
}

export async function resumeQueue(): Promise<{ paused: boolean }> {
  return bridgeFetch<{ paused: boolean }>("resume", { method: "POST" });
}

export async function restartBrowser(): Promise<{
  ok: boolean;
  bridge_state: string;
}> {
  return bridgeFetch<{ ok: boolean; bridge_state: string }>("restart-browser", {
    method: "POST",
  });
}

export async function forceSync(): Promise<{
  ok: boolean;
  sync: AdminStatus["drive_sync"];
}> {
  return bridgeFetch<{ ok: boolean; sync: AdminStatus["drive_sync"] }>("sync", {
    method: "POST",
  });
}

export async function cancelJob(
  jobId: string
): Promise<{ cancelled: boolean; job_id: string }> {
  return bridgeFetch<{ cancelled: boolean; job_id: string }>(
    `cancel/${encodeURIComponent(jobId)}`,
    { method: "POST" }
  );
}

export async function fetchScreenshotBlob(): Promise<Blob> {
  let res: Response;
  try {
    res = await fetch("/api/bridge/screenshot", {
      method: "POST",
      cache: "no-store",
    });
  } catch {
    throw new BridgeApiError("Backend offline", { status: 502, offline: true });
  }

  if (res.status === 401) {
    throw new BridgeApiError("Session expired", {
      status: 401,
      unauthorized: true,
    });
  }

  if (!res.ok) {
    const { message, offline } = await parseErrorMessage(res);
    throw new BridgeApiError(message, { status: res.status, offline });
  }

  return await res.blob();
}
