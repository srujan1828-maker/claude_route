# Architecture & Implementation Decisions

1. **Repository Root**: The prompt diagram labels the root `webchat-bridge/`. We use the workspace root (`d:\AI_WEB_API`) directly as the monorepo root (`backend/`, `frontend/`, `docs/`, `.github/`, `README.md`) so GitHub Actions workflows and Docker Compose sit at standard root paths.
2. **Missing Prototype Files**: The six starter prototype files (`server.py`, `prompt_builder.py`, `webchat.py`, `sites.json`, `requirements.txt`, `README.md`) were not attached in the workspace. We implement the clean modular architecture in `backend/app/` from scratch while preserving the exact described design: FastAPI + Playwright persistent profile + text tool protocol `@@TOOL_CALL@@{json}@@END@@` + `sites.json` selector configuration.
3. **Anthropic Wire Protocol & Error Mapping**:
   - `POST /v1/messages` implements Anthropic Messages API request/response schemas, both non-streaming JSON and `stream: true` SSE (`message_start`, `content_block_start`, `content_block_delta`, `content_block_stop`, `message_delta`, `message_stop`).
   - Error responses always use `{"type": "error", "error": {"type": "<error_type>", "message": "<msg>"}}`.
   - Status mapping: `401` (`authentication_error`), `403` (`permission_error`), `413` (`request_too_large`), `429` (`rate_limit_error`), `529` (`overloaded_error` when queue/bridge is paused or overloaded), `500` (`api_error`).
   - Auth scope separation: `AGENT_API_KEY` grants access ONLY to `/v1/*`; `ADMIN_API_KEY` grants access ONLY to `/admin/*`. Passing an admin key to `/v1/*` returns `403` (or `401` if invalid) so scopes are strictly isolated.
4. **Runtime Agent Key Rotation**:
   - `POST /admin/keys/rotate-agent` generates a new `sk-bridge-...` key using `secrets.token_urlsafe(32)`, atomically writes it to `<DATA_DIR>/agent_key.txt` (with `0600` permissions on POSIX), updates in-memory auth state immediately, and returns the plaintext key once. On startup, if `<DATA_DIR>/agent_key.txt` exists, it overrides the initial `AGENT_API_KEY` env value so rotated keys survive container restarts.
5. **Tool Protocol & Injection Defense**:
   - Tool calls are delimited by `@@TOOL_CALL@@` and `@@END@@`.
   - To avoid parsing tool-call examples inside markdown code fences as live tool calls unless intended, and to defend against prompt/tool-call injection:
     - Only tool names declared in the request's `tools` array are accepted as `tool_use` blocks; unknown tool names trigger the single correction retry and otherwise fall back to plain text.
     - Valid JSON is validated against the tool's `input_schema` via `jsonschema`.
     - If `tools` is empty/omitted in the request, `@@TOOL_CALL@@` markers in the reply are treated as plain text (never emitted as `tool_use`).
6. **Browser Driver & Bot-Detection Policy**:
   - Uses standard Playwright Chromium with a persistent user data dir (`<DATA_DIR>/profile`), headed under Xvfb (`HEADLESS=false` by default in Docker).
   - No captcha solving, fingerprint spoofing, or bot-detection evasion is implemented. When `logged_out`, `captcha`, or `rate_limited` indicators match, the bridge transitions `bridge_state`, pauses the job queue, emits an SSE event, and awaits manual intervention via SSH-tunneled noVNC + `POST /admin/resume`.
7. **Storage & Google Drive Sync**:
   - `bridge_log.jsonl` uses single-file append with `asyncio.Lock` + file flush (`fsync` optional/safe).
   - Secret redaction masks common API key prefixes (`sk-`, `sk-ant-`, `AIza`, `ghp_`, `gho_`, `xoxb-`, `xoxp-`, `AKIA`), `Authorization: Bearer ...` headers, and `.env`-style `SECRET/KEY/TOKEN/PASSWORD=...` assignments before writing.
   - `StorageBackend` interface supports `drive`, `local`, and `s3`. `DriveStorageBackend` uses OAuth2 refresh token (`drive.file` scope) via `httpx` against the Google Drive v3 multipart/media upload endpoint (`PATCH https://www.googleapis.com/upload/drive/v3/files/{fileId}?uploadType=media`) so it updates the single file in place without heavy SDK bloat, debounced by `DRIVE_SYNC_SECONDS` with exponential backoff and never failing chat requests.
8. **Frontend Auth & SSE Proxy**:
   - Next.js App Router uses `jose` (HS256 signed JWT in `httpOnly`, `sameSite=lax`, `secure` in prod cookie) verified in route handlers.
   - All backend calls go through `/api/bridge/*` server-side route handlers using `BACKEND_URL` and `BACKEND_ADMIN_KEY`. The browser never receives `BACKEND_ADMIN_KEY`.
   - `frontend/src/app/api/bridge/[...path]/route.ts` streams `/admin/events` SSE directly using Web `ReadableStream` without buffering.
9. **Local Mock Mode**:
   - `MOCK_MODE=true` routes Playwright to `MOCK_SITE_URL` (`http://127.0.0.1:8099` by default) served by `backend/scripts/mock_chat_site.py`.
   - The mock site implements the exact selector structure in `sites.json` (`mock` profile) and includes stateful test endpoints (`/mock/set-state`) so tests and chaos suites can deterministically simulate streaming replies, multi-turn tool use, captchas, logouts, rate limits, and errors.
