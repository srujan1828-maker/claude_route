# WebChat Bridge — Architecture & Interface Plan (Phase A)

This document freezes the module boundaries, HTTP/SSE contracts, TypeScript types, and task ownership before parallel Phase B construction.

## 1. System Architecture

```mermaid
flowchart LR
    Agent["Coding Agent (Claude Code / Anthropic SDK)"] -->|POST /v1/messages (x-api-key: AGENT_API_KEY)| API["FastAPI Backend (/v1/*)"]
    API --> Queue["FIFO Job Queue + Single Browser Lock"]
    Queue --> Builder["Prompt Builder + Tool Protocol"]
    Queue --> Driver["Playwright Driver (Persistent Profile + Xvfb)"]
    Driver <-->|UI Automation| WebChat["ChatGPT / Mock Chat Site"]
    Queue --> LogStore["JSONL LogStore + Secret Redactor"]
    LogStore -->|Debounced Sync| Storage["Storage Backend (Drive / Local / S3)"]
    AdminUI["Next.js Dashboard (Vercel)"] -->|httpOnly Cookie Auth| Proxy["Next.js /api/bridge/* Proxy"]
    Proxy -->|ADMIN_API_KEY (server-only)| AdminAPI["FastAPI Admin API (/admin/*)"]
    AdminAPI --> Queue
    AdminAPI --> LogStore
    AdminAPI --> EventBus["SSE EventBus (/admin/events)"]
```

## 2. Backend Module Contracts (`backend/app/`)

### 2.1 `app/config.py`
`Settings(BaseSettings)` loaded from environment / `.env`:
- `HOST: str = "0.0.0.0"`
- `PORT: int = 8000`
- `ENV: Literal["development", "production"] = "development"`
- `DATA_DIR: Path = Path("/data")`
- `AGENT_API_KEY: str = "dev-agent-key-change-me"`
- `ADMIN_API_KEY: str = "dev-admin-key-change-me"`
- `FRONTEND_ORIGIN: str = "http://localhost:3000"`
- `RATE_LIMIT_AGENT: str = "30/minute"`
- `RATE_LIMIT_ADMIN: str = "120/minute"`
- `MAX_BODY_BYTES: int = 2_097_152` (2 MiB)
- `HEADLESS: bool = False`
- `MOCK_MODE: bool = False`
- `MOCK_SITE_URL: str = "http://127.0.0.1:8099"`
- `TARGET_SITE: str = "chatgpt"` (overridden to `"mock"` when `MOCK_MODE=True`)
- `CONVERSATION_MODE: Literal["new_chat", "reuse"] = "new_chat"`
- `REPLY_TIMEOUT_SECONDS: int = 180`
- `REPLY_STABLE_SECONDS: float = 1.5`
- `MAX_TOOL_RESULT_CHARS: int = 12000`
- `QUEUE_MAX_SIZE: int = 20`
- `LOG_FULL_PROMPTS: bool = False`
- `STORAGE_BACKEND: Literal["drive", "local", "s3"] = "local"`
- `DRIVE_SYNC_SECONDS: int = 30`
- `GOOGLE_CLIENT_ID: str = ""`
- `GOOGLE_CLIENT_SECRET: str = ""`
- `GOOGLE_REFRESH_TOKEN: str = ""`
- `DRIVE_FILE_ID: str = ""`
- `S3_BUCKET: str = ""`
- `S3_KEY: str = "bridge_log.jsonl"`
- `S3_REGION: str = "us-east-1"`
- `PUBLIC_BASE_URL: str = "http://localhost:8000"`
- `VERSION: str = "0.1.0"`

Startup production guard: if `ENV == "production"`, reject startup if `AGENT_API_KEY` or `ADMIN_API_KEY` is empty, shorter than 16 chars, equals a known placeholder (`dev-...`, `changeme`), or if `AGENT_API_KEY == ADMIN_API_KEY`.

Runtime mutable config (`RuntimeConfig`):
- `reply_timeout_seconds: int`
- `reply_stable_seconds: float`
- `conversation_mode: Literal["new_chat", "reuse"]`
- `log_full_prompts: bool`
- `max_tool_result_chars: int`

### 2.2 `app/auth.py`
- `extract_bearer_or_x_api_key(request: Request) -> str | None`
- `require_agent_key(request: Request) -> str`:
  - Missing/invalid key -> HTTP `401` Anthropic error `authentication_error`
  - Matches `ADMIN_API_KEY` -> HTTP `403` Anthropic error `permission_error` ("Admin key cannot be used on agent endpoints")
  - Matches active `AGENT_API_KEY` (constant-time `hmac.compare_digest`) -> returns key
- `require_admin_key(request: Request) -> str`:
  - Missing/invalid key -> HTTP `401`
  - Matches `AGENT_API_KEY` -> HTTP `403` ("Agent key cannot be used on admin endpoints")
  - Matches `ADMIN_API_KEY` -> returns key
- `KeyManager`: manages active `agent_key` in memory + `<DATA_DIR>/agent_key.txt` persistence and `rotate_agent_key() -> str`.

### 2.3 `app/bridge/prompt_builder.py`
- `build_prompt(request: MessagesRequest, max_tool_result_chars: int = 12000) -> BuiltPrompt`:
  - `BuiltPrompt(prompt_text: str, system_chars: int, n_messages: int, n_tools: int, last_user_text: str)`
  - Flattens `system` (str or list of text blocks), `tools` (JSON schema definitions + `@@TOOL_CALL@@{json}@@END@@` instructions), and `messages` (`user` / `assistant` with `text`, `tool_use`, `tool_result`, `image` -> `[image omitted]`).
  - Truncates `tool_result` content exceeding `max_tool_result_chars` keeping head (60%) + `\n...[truncated N chars]...\n` + tail (40%).

### 2.4 `app/bridge/tool_protocol.py`
- `parse_reply(raw_text: str, tools: list[ToolDef] | None) -> ParsedReply`:
  - `ParsedReply(content_blocks: list[dict], tool_calls: list[dict], stop_reason: Literal["end_turn", "tool_use"], validation_errors: list[str])`
  - Finds `@@TOOL_CALL@@(.*?)@@END@@` (DOTALL), ignoring occurrences inside triple-backtick code fences unless no non-fenced tool calls exist or careful extraction is unambiguous; parses JSON, checks tool name in `tools`, validates `input` against `tool.input_schema` using `jsonschema.validate`.
  - Assigns IDs `f"toolu_{uuid4().hex[:24]}"`.
  - `build_correction_prompt(errors: list[str]) -> str` for the single auto-retry.

### 2.5 `app/bridge/webchat.py`
- `BridgeState = Literal["starting", "ready", "logged_out", "captcha", "rate_limited", "error"]`
- `class WebChatDriver`:
  - `async def start() -> None`
  - `async def stop() -> None`
  - `async def restart() -> None`
  - `async def check_health() -> BridgeState`
  - `async def send_prompt(self, prompt: str, new_chat: bool, timeout_s: int, stable_s: float, cancel_check: Callable[[], Awaitable[bool]] | None = None) -> str`
  - `async def screenshot() -> bytes`
  - `def get_state() -> dict` (`bridge_state`, `browser_alive`, `last_error`, `target_site`, `current_url`)

### 2.6 `app/jobs.py`
- `JobStatus = Literal["queued", "running", "done", "failed", "cancelled"]`
- `class JobManager`:
  - Single FIFO queue + 1 worker holding `asyncio.Lock` over the browser.
  - `enqueue_and_wait(request, client_ip_hash, is_disconnected) -> JobResult`
  - Handles tool validation retry once (`send_prompt` with correction message).
  - Handles pause/resume (`paused` flag; when paused or `bridge_state in {"logged_out", "captcha", "rate_limited"}`, `/v1/messages` rejects with `529 overloaded_error` or pauses waiting jobs cleanly).
  - `cancel(job_id: str) -> bool`
  - `pause() -> None` / `resume() -> None`
  - `status() -> dict` (`queue_length`, `current_job`, `paused`, `last_successful_reply_at`)

### 2.7 `app/storage/logstore.py` & `app/storage/drive.py`
- `redact_secrets(text: str) -> str`
- `LogRecord`:
  `{id, ts, client_ip_hash, model, request: {system_chars, n_messages, n_tools, last_user_text}, prompt_chars, full_prompt (optional), reply_text, tool_calls, stop_reason, tokens_est, latency_ms, status, error}`
- `LogStore`:
  - `append(record: LogRecord) -> None` (redacts text fields, writes 1 compact JSON line to `<DATA_DIR>/bridge_log.jsonl`, notifies storage backend)
  - `query(limit: int = 50, cursor: str | None = None, status: str | None = None, q: str | None = None) -> dict` (`items`, `next_cursor`, `total`)
  - `get(record_id: str) -> LogRecord | None`
  - `stats() -> dict` (`total_requests`, `success_rate`, `avg_latency_ms`, `p95_latency_ms`, `total_tokens_est`, `hourly`, `daily`, `tool_counts`)
  - `export(fmt: Literal["md", "jsonl", "json"]) -> tuple[str, str]` (`content`, `media_type`)
- `StorageBackend` ABC in `drive.py`:
  - `notify_dirty()`, `sync_now()`, `shutdown()`, `status() -> dict`
  - `DriveStorageBackend`, `LocalStorageBackend`, `S3StorageBackend`

### 2.8 HTTP API Endpoints

#### `/v1/*` (Agent Key required)
- `POST /v1/messages` -> Anthropic Message JSON or SSE stream (`message_start`, `content_block_start`, `content_block_delta`, `content_block_stop`, `message_delta`, `message_stop`)
- `POST /v1/messages/count_tokens` -> `{"input_tokens": <int>}`
- `GET /v1/models` -> `{"data": [{"id": "web-bridge", "type": "model", "display_name": "WebChat Bridge", "created_at": "..."}], "has_more": false, "first_id": "web-bridge", "last_id": "web-bridge"}`

#### Health (No Auth)
- `GET /healthz` -> `200 {"status": "ok", "version": "..."}`
- `GET /readyz` -> `200` if `bridge_state == "ready"` and not paused, else `503 {"status": "not_ready", "bridge_state": "...", "paused": bool}`

#### `/admin/*` (Admin Key required)
- `GET /admin/status` -> `AdminStatusResponse`
- `GET /admin/requests?limit&cursor&status&q` -> `PaginatedRequests`
- `GET /admin/requests/{id}` -> `LogRecord`
- `GET /admin/stats` -> `StatsResponse`
- `GET /admin/export?format=md|jsonl|json` -> downloadable file
- `GET /admin/events` -> SSE stream (`event: bridge_event\ndata: {...}\n\n`)
- `POST /admin/sync` -> `{"ok": true, "sync": {...}}`
- `POST /admin/pause` -> `{"paused": true}`
- `POST /admin/resume` -> `{"paused": false}`
- `POST /admin/restart-browser` -> `{"ok": true, "bridge_state": "..."}`
- `POST /admin/screenshot` -> `image/png` binary
- `POST /admin/cancel/{job_id}` -> `{"cancelled": bool, "job_id": "..."}`
- `GET /admin/config` -> `RuntimeConfig`
- `PUT /admin/config` -> `RuntimeConfig`
- `GET /admin/connection` -> `{"base_url": "...", "model": "web-bridge", "env_lines": "...", "curl_example": "..."}` (NEVER includes `ADMIN_API_KEY` or raw `AGENT_API_KEY` unless masked/shown? Wait: connection info for Claude Code needs `ANTHROPIC_BASE_URL` and `ANTHROPIC_AUTH_TOKEN` — show `AGENT_API_KEY` or placeholder/masked if desired; prompt says "returns the ready-to-copy connection info for agents: base URL, and the exact env lines for Claude Code (ANTHROPIC_BASE_URL, ANTHROPIC_AUTH_TOKEN, ANTHROPIC_MODEL, ANTHROPIC_SMALL_FAST_MODEL). Never include the admin key in this response." So include active agent key or configured token, NEVER admin key!)
- `POST /admin/keys/rotate-agent` -> `{"agent_api_key": "sk-bridge-..."}`

## 3. Frontend TypeScript Types (`frontend/src/lib/types.ts`)
Shared contract mirroring `/admin/*` JSON schemas:
- `BridgeState = "starting" | "ready" | "logged_out" | "captcha" | "rate_limited" | "error"`
- `AdminStatus`, `LogRecord`, `PaginatedRequests`, `StatsResponse`, `RuntimeConfig`, `BridgeEvent`, `ConnectionInfo`

## 4. Phase B Task Split (Disjoint Ownership)
1. **agent-core**: `backend/app/models.py`, `backend/app/bridge/prompt_builder.py`, `backend/app/bridge/tool_protocol.py`, `backend/app/api/messages.py`, `backend/tests/test_prompt_builder.py`, `backend/tests/test_tool_protocol.py`, `backend/tests/test_messages_api.py`
2. **agent-browser**: `backend/app/bridge/sites.json`, `backend/app/bridge/webchat.py`, `backend/app/jobs.py`, `backend/scripts/mock_chat_site.py`, `backend/tests/test_webchat.py`, `backend/tests/test_jobs.py`
3. **agent-storage**: `backend/app/storage/redaction.py`, `backend/app/storage/logstore.py`, `backend/app/storage/drive.py`, `backend/scripts/drive_auth.py`, `backend/tests/test_logstore.py`, `backend/tests/test_drive.py`
4. **agent-admin**: `backend/app/config.py`, `backend/app/auth.py`, `backend/app/api/events.py`, `backend/app/api/admin.py`, `backend/app/main.py`, `backend/tests/test_auth.py`, `backend/tests/test_admin_api.py`
5. **agent-frontend**: `frontend/**` (Next.js App Router, Tailwind, Recharts, jose auth, API proxy, components, Playwright smoke tests)
6. **agent-infra**: `backend/Dockerfile`, `backend/docker-compose.yml`, `backend/entrypoint.sh`, `backend/fly.toml`, `backend/.env.example`, `backend/requirements.txt`, `backend/pyproject.toml`, `.github/workflows/ci.yml`, `docs/DEPLOY.md`, `docs/CLAUDE_CODE_SETUP.md`, `README.md`
