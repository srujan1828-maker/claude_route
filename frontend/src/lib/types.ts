export type BridgeState =
  | "starting"
  | "ready"
  | "logged_out"
  | "captcha"
  | "rate_limited"
  | "error";

export type JobStatus = "queued" | "running" | "done" | "failed" | "cancelled";
export type ConversationMode = "new_chat" | "reuse";

export interface CurrentJobInfo {
  id: string;
  status: JobStatus;
  queued_at: string;
  started_at?: string | null;
  elapsed_ms: number;
}

export interface StorageSyncStatus {
  backend: string;
  last_sync_at?: string | null;
  last_sync_status: string;
  last_error?: string | null;
  dirty: boolean;
  target_url?: string | null;
  file_id?: string | null;
}

export interface AdminStatus {
  bridge_state: BridgeState;
  paused: boolean;
  queue_length: number;
  current_job: CurrentJobInfo | null;
  uptime_seconds: number;
  browser_alive: boolean;
  last_successful_reply_at: string | null;
  last_error: string | null;
  drive_sync: StorageSyncStatus;
  version: string;
  mock_mode?: boolean;
}

export interface RequestSummary {
  system_chars: number;
  n_messages: number;
  n_tools: number;
  last_user_text: string;
}

export interface ToolCallEntry {
  id?: string;
  name?: string;
  input?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface LogRecord {
  id: string;
  ts: string;
  client_ip_hash: string;
  model: string;
  request: RequestSummary;
  prompt_chars: number;
  full_prompt?: string | null;
  reply_text: string;
  tool_calls: ToolCallEntry[];
  stop_reason: string;
  tokens_est: {
    input: number;
    output: number;
  };
  latency_ms: number;
  status: "done" | "failed" | "cancelled";
  error?: string | null;
}

export interface PaginatedRequests {
  items: LogRecord[];
  next_cursor: string | null;
  total: number;
}

export interface TimeBucketStat {
  bucket: string;
  count: number;
  errors?: number;
  avg_latency_ms?: number;
}

export interface ToolCountStat {
  name: string;
  count: number;
}

export interface StatsResponse {
  total_requests: number;
  success_count?: number;
  failed_count?: number;
  cancelled_count?: number;
  success_rate: number;
  avg_latency_ms: number;
  p95_latency_ms: number;
  total_tokens_est:
    | number
    | {
        input: number;
        output: number;
      };
  hourly: TimeBucketStat[];
  daily: TimeBucketStat[];
  tool_counts: Record<string, number> | ToolCountStat[];
}

export interface RuntimeConfig {
  reply_timeout_seconds: number;
  reply_stable_seconds: number;
  conversation_mode: ConversationMode;
  log_full_prompts: boolean;
  max_tool_result_chars: number;
}

export interface BridgeEvent {
  id: string;
  ts: string;
  type: string;
  data: Record<string, unknown>;
}

export interface ConnectionInfo {
  base_url: string;
  model: string;
  env_lines: string;
  curl_example: string;
  agent_api_key?: string;
  agent_key_masked?: string;
}

export interface TestConnectionResult {
  ok: boolean;
  latency_ms: number;
  reply?: string;
  model?: string;
  stop_reason?: string;
  error?: string;
  offline?: boolean;
}
