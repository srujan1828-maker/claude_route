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
  target_site?: string;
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
  provider_id?: string | null;
  provider_name?: string | null;
  failover_from?: string | null;
}

export interface PaginatedRequests {
  items: LogRecord[];
  next_cursor: string | null;
  total: number;
}

export interface TimeBucketStat {
  bucket: string;
  count: number;
  errors: number;
}

export interface ToolCountStat {
  name: string;
  count: number;
}

export interface StatsResponse {
  total_requests: number;
  success_count: number;
  failed_count: number;
  cancelled_count: number;
  success_rate: number;
  avg_latency_ms: number;
  p95_latency_ms: number;
  total_tokens_est: {
    input: number;
    output: number;
  };
  hourly: TimeBucketStat[];
  daily: TimeBucketStat[];
  tool_counts: ToolCountStat[];
}

export interface RuntimeConfig {
  reply_timeout_seconds: number;
  reply_stable_seconds: number;
  conversation_mode: ConversationMode;
  log_full_prompts: boolean;
  max_tool_result_chars: number;
  max_prompt_chars?: number;
  target_site?: string;
  auto_failover?: boolean;
  obsidian_enabled?: boolean;
  obsidian_vault_path?: string;
  obsidian_max_context_chars?: number;
}

export type ProviderKind =
  | "openai_compatible"
  | "gemini"
  | "anthropic"
  | "webchat";

export type ProviderPreset =
  | "nvidia"
  | "grok"
  | "gemini"
  | "deepseek"
  | "groq"
  | "openrouter"
  | "openai"
  | "anthropic"
  | "mistral"
  | "together"
  | "fireworks"
  | "cerebras"
  | "perplexity"
  | "ollama"
  | "custom"
  | "webchat";

export type ProviderStatus =
  | "ready"
  | "cooldown"
  | "exhausted"
  | "disabled"
  | "error";

export interface ProviderPresetMeta {
  label: string;
  kind: ProviderKind;
  base_url: string;
  default_model: string;
  suggested_models: string[];
  requires_key: boolean;
}

export interface ProviderConfigView {
  id: string;
  name: string;
  preset: ProviderPreset;
  kind: ProviderKind;
  base_url: string;
  model: string;
  has_api_key: boolean;
  api_key_masked: string;
  enabled: boolean;
  priority: number;
  status: ProviderStatus;
  token_limit: number;
  used_input_tokens: number;
  used_output_tokens: number;
  total_tokens_used: number;
  requests_count: number;
  cooldown_until?: string | null;
  last_error?: string | null;
  last_used_at?: string | null;
  target_site?: string | null;
}

export interface ProvidersResponse {
  providers: ProviderConfigView[];
  presets: Record<string, ProviderPresetMeta>;
  auto_failover: boolean;
}

export interface ObsidianNoteEntry {
  path: string;
  size_bytes: number;
  updated_at: string;
  preview: string;
}

export interface ObsidianOverview {
  obsidian_enabled: boolean;
  obsidian_vault_path: string;
  obsidian_max_context_chars: number;
  notes: ObsidianNoteEntry[];
}

export interface SitesResponse {
  sites: string[];
  active: string;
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
