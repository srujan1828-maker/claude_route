# WebChat Bridge — Independent QA Acceptance Report

**Verifier:** `qa-tester` (independent verification; no backend or frontend source files modified)  
**Workspace:** `d:\AI_WEB_API`  
**Date:** 2026-11-24  

---

## Summary Table (9 Acceptance Checks)

| Check | Description | Result | Notes |
|---|---|---|---|
| **Check 1** | Docker Compose (`MOCK_MODE=true`) & local startup (`/healthz`, `/readyz`) | **PARTIAL (Docker Blocked / Local PASS)** | Docker Compose YAML validates cleanly, but Docker Desktop daemon is not running on host (`dockerDesktopLinuxEngine` named pipe missing). Bare local startup on `127.0.0.1:18000` + `127.0.0.1:18099` returned `200` on `/healthz` and `/readyz`. |
| **Check 2** | `/v1/messages` with `tools` returns valid Anthropic `tool_use` (non-streaming & `stream: true` SSE) | **PASS** | Both non-streaming JSON and SSE stream returned `stop_reason: "tool_use"` with `toolu_*` ID and valid `read_file` input. |
| **Check 3** | Second `/v1/messages` with `tool_result` returns final text answer (`stop_reason: "end_turn"`) | **PASS** | Follow-up turn returned `200` with `stop_reason: "end_turn"` and text citing the `tool_result` payload. |
| **Check 4** | Auth isolation on `/v1/messages` (no key -> `401`; `ADMIN_API_KEY` -> `403`/`401`) | **PASS** | Missing key -> `401 authentication_error`; invalid key -> `401 authentication_error`; `ADMIN_API_KEY` -> `403 permission_error`. |
| **Check 5** | `bridge_log.jsonl` has 1 line per request and redacts secrets (`sk-test...`, `API_KEY=secret123`) | **PASS (Local)** | 4 valid JSON lines written for 4 `/v1/messages` requests; `sk-test1234567890abcdef` and `secret123` replaced with `[REDACTED]`. (Docker volume not verified due to Check 1 daemon block; see Low/Medium note on inline `KEY=val` edge case.) |
| **Check 6** | Drive sync (mocked) updates the same `file_id`, debounces writes, and failures never break chat | **PASS** | 3 rapid `LogStore.append` writes coalesced into 1 `PATCH .../files/fixed-drive-file-id?uploadType=media`; simulated `403` failure recorded `last_sync_status: "error"` without breaking appends/requests. |
| **Check 7** | Admin endpoints (`/admin/status`, `/admin/requests`, `/admin/stats`, `/admin/events`, `/admin/screenshot`) auth & functionality | **PASS** | All 5 required endpoints (plus `/admin/connection`) returned `200` with `ADMIN_API_KEY` and rejected missing (`401`) and `AGENT_API_KEY` (`403`). |
| **Check 8** | Frontend builds, logs in with `DASHBOARD_PASSWORD`, shows live status & live feed against local backend, zero `BACKEND_ADMIN_KEY` leaks | **PASS** | Production `next start` on `127.0.0.1:13000` wired to live FastAPI (`127.0.0.1:18000`) logged in, showed `Bridge status: Ready`, displayed live `job_finished` SSE event, passed `Test Connection`, and leaked `0` admin keys across 17 checked responses and DOM. |
| **Check 9** | Backend `ruff check .`, `pytest -v`; Frontend `tsc --noEmit`, `npm run lint`, `npm run build`, `npx playwright test` | **PASS** | `ruff`: 0 issues; `pytest`: 75 passed (153.51s); `tsc`: 0 errors; `eslint`: 0 errors; `next build`: succeeded; Playwright smoke suite: 3 passed (20.1s). |

---

## Severity-Classified Findings

### [HIGH / ENVIRONMENT BLOCKER]
1. **Docker Desktop daemon unavailable on verification host (Check 1 Docker container path unverified)**
   - **Scope:** `backend/docker-compose.yml`, `backend/Dockerfile`, `backend/entrypoint.sh`
   - **Reproduction:**
     ```powershell
     Set-Location d:\AI_WEB_API\backend
     docker compose up --build -d
     ```
   - **Observed Output:**
     ```text
     unable to get image 'backend-webchat-bridge': failed to connect to the docker API at
     npipe:////./pipe/dockerDesktopLinuxEngine; check if the path is correct and if the daemon is running:
     open //./pipe/dockerDesktopLinuxEngine: The system cannot find the file specified.
     EXIT:1
     ```
   - **Note:** `docker compose -f d:\AI_WEB_API\backend\docker-compose.yml config` passed (exit `0`), confirming valid Compose syntax, port bindings (`127.0.0.1:8000:8000`, `127.0.0.1:6080:6080`), `/data` volume (`bridge_data`), and `healthcheck`. Container runtime execution (Xvfb, `entrypoint.sh`, and Docker volume `/data/bridge_log.jsonl`) could not be executed without a running Docker daemon.

### [MEDIUM]
2. **Inline `KEY=value` secrets mid-line are not matched by `_ENV_ASSIGNMENT_PATTERN` (Check 5 edge case)**
   - **Scope:** `backend/app/storage/redaction.py:27-30`
   - **Detail:** Line-start `API_KEY=secret123` (as tested in Check 5) is properly redacted to `API_KEY=[REDACTED]`, because `_ENV_ASSIGNMENT_PATTERN` uses `^...$` with `re.MULTILINE`. However, an inline assignment such as `here is API_KEY=secret123 inline` on the middle of a line does not match `^` and would not be redacted unless it starts with a known token prefix like `sk-`.

### [LOW]
3. **Diagnostic `uvicorn` access-log pipe deadlock risk if `mock_chat_site.py` stdout is captured without draining**
   - **Scope:** `backend/scripts/mock_chat_site.py:631` (runs `log_level="info"` by default; HTML polls `GET /mock/state` every 120ms)
   - **Detail:** During QA harness execution on Windows, spawning `mock_chat_site.py` with an unconsumed `stdout=PIPE` deadlocked the mock server after ~10 seconds once `GET /mock/state` access logs filled the OS pipe buffer. Redirecting output to `DEVNULL` or a log file avoids this; `backend/entrypoint.sh` runs `mock_chat_site.py &` directly to container stdout so Docker is unaffected, though adding `--log-level warning` (or quieter access logs for `/mock/state`) would make local scripts more resilient.

4. **Frontend `smoke.spec.ts` runs against an internal Node mock server rather than the real Python backend**
   - **Scope:** `frontend/playwright.config.ts:26`, `frontend/tests/smoke.spec.ts:8-203`
   - **Detail:** `npx playwright test` passes 3/3 using an in-test Node HTTP mock on port `18999`. Live integration against the real FastAPI backend was verified separately in Check 8 (`127.0.0.1:13000` -> `127.0.0.1:18000` -> `127.0.0.1:18099`).

---

## Detailed Observed Outputs per Check

### Check 1 — Docker Compose & Bare Local Startup
- `docker compose -f d:\AI_WEB_API\backend\docker-compose.yml config` -> exit `0` (valid YAML, `DATA_DIR: /data`, `PORT: "8000"`, `shm_size: "1073741824"`, `bridge_data:/data`).
- `docker compose up --build -d` -> exit `1` (Docker Desktop Linux engine pipe missing).
- Bare local startup (`mock_chat_site.py` on `127.0.0.1:18099`, `uvicorn app.main:app` on `127.0.0.1:18000`, `MOCK_MODE=true`, `HEADLESS=true`, temp `DATA_DIR`):
  - `GET /healthz` -> `200 {"status": "ok", "version": "0.1.0"}`
  - `GET /readyz` -> `200 {"status": "ready", "bridge_state": "ready", "paused": false}`

### Check 2 — `/v1/messages` Tool Use (Non-Streaming & Streaming SSE)
- Request: `POST /v1/messages` with `tools=[read_file]` and message `'Please read "README.md"'`.
- Non-streaming response (`200 OK`):
  ```json
  {
    "id": "msg_c50ce96890df47309f514e81",
    "type": "message",
    "role": "assistant",
    "model": "web-bridge",
    "content": [
      {"type": "text", "text": "Using tool read_file."},
      {"type": "tool_use", "id": "toolu_81b878a807024abf8b1dc75c", "name": "read_file", "input": {"path": "README.md"}}
    ],
    "stop_reason": "tool_use",
    "stop_sequence": null,
    "usage": {"input_tokens": 296, "output_tokens": 23}
  }
  ```
- Streaming (`stream: true`) response (`200 OK`, `text/event-stream`):
  - Event sequence: `['message_start', 'ping', 'content_block_start', 'content_block_delta', 'content_block_stop', 'content_block_start', 'content_block_delta', 'content_block_stop', 'message_delta', 'message_stop']`
  - `message_delta.delta.stop_reason == "tool_use"`
  - Reconstructed `input_json_delta` payload: `{"path": "README.md"}`

### Check 3 — Follow-up Request with `tool_result`
- Request: `POST /v1/messages` containing assistant `tool_use` (`toolu_81b878a807024abf8b1dc75c`) and user `tool_result` (`"WebChat Bridge README verified successfully."`).
- Response (`200 OK`):
  ```json
  {
    "id": "msg_3c3fde7a7d1246fdb5b94fb0",
    "type": "message",
    "role": "assistant",
    "model": "web-bridge",
    "content": [
      {"type": "text", "text": "Completed based on tool result: WebChat Bridge README verified successfully."}
    ],
    "stop_reason": "end_turn",
    "stop_sequence": null,
    "usage": {"input_tokens": 353, "output_tokens": 19}
  }
  ```

### Check 4 — `/v1/messages` Authentication Isolation
- No key -> `401`: `{"type": "error", "error": {"type": "authentication_error", "message": "Missing API key"}}`
- Invalid key -> `401`: `{"type": "error", "error": {"type": "authentication_error", "message": "Invalid API key"}}`
- `ADMIN_API_KEY` -> `403`: `{"type": "error", "error": {"type": "permission_error", "message": "Admin key is not permitted on /v1 endpoints"}}`

### Check 5 — `bridge_log.jsonl` Integrity & Secret Redaction
- Enabled `log_full_prompts: true` via `PUT /admin/config` (`200 OK`), then sent `POST /v1/messages` with `"Here is a secret sk-test1234567890abcdef and env:\nAPI_KEY=secret123\nplease echo."`.
- Observed `<DATA_DIR>/bridge_log.jsonl`:
  - `4` lines total matching the `4` `/v1/messages` requests; all `4` lines valid JSON.
  - Neither `sk-test1234567890abcdef` nor `secret123` appeared anywhere in `bridge_log.jsonl`.
  - Recorded `request.last_user_text`:
    ```text
    Here is a secret [REDACTED] and env:
    API_KEY=[REDACTED]
    please echo.
    ```

### Check 6 — Mocked Google Drive Sync
- Tested `LogStore` + `DriveStorageBackend` with `httpx.MockTransport`:
  - 3 rapid `LogStore.append` calls with `debounce_seconds=0.15` coalesced into `1` `PATCH https://www.googleapis.com/upload/drive/v3/files/fixed-drive-file-id?uploadType=media` containing all 3 JSONL lines (same `file_id`, no `POST` file creation).
  - Simulated `403 Forbidden` Drive response transitioned `status().last_sync_status` to `"error"`, while `LogStore.append` succeeded cleanly without raising.
  - Confirmed by `backend/tests/test_drive.py` (7/7 passed).

### Check 7 — Admin Endpoints Auth & Functionality
- `GET /admin/status`: admin=`200`, missing=`401`, agent=`403`
- `GET /admin/requests`: admin=`200`, missing=`401`, agent=`403`
- `GET /admin/stats`: admin=`200`, missing=`401`, agent=`403`
- `GET /admin/connection`: admin=`200`, missing=`401`, agent=`403` (`ADMIN_API_KEY` absent from payload)
- `POST /admin/screenshot`: admin=`200` (`28636` bytes valid PNG), missing=`401`, agent=`403`
- `GET /admin/events`: admin=`200` (`text/event-stream`, emitted `event: bridge_event` `state_changed`), missing=`401`, agent=`403`

### Check 8 — Live Frontend Against Local Backend
- Started `next start -p 13000 -H 127.0.0.1` configured with `BACKEND_URL=http://127.0.0.1:18000`, `BACKEND_ADMIN_KEY`, `DASHBOARD_PASSWORD`, and `SESSION_SECRET`.
- Verified via headless Chromium Playwright:
  - Unauthenticated `/` redirected to `/login`.
  - Signed in with `DASHBOARD_PASSWORD` -> `/` showed `Bridge status: Ready`.
  - Opened **Live feed** tab and sent a live `POST /v1/messages` -> `job_finished` SSE event rendered in real time.
  - Opened **Requests** tab -> `"Live dashboard SSE verification"` request appeared.
  - Opened **Connect** tab -> clicked **Test Connection** -> `"End-to-end test succeeded"`.
  - Checked `17` browser-visible responses (HTML/JS/JSON) and full page DOM: `0` occurrences of `BACKEND_ADMIN_KEY`.

### Check 9 — Full Test & Static Analysis Suites
- Backend (`d:\AI_WEB_API\backend`):
  - `.venv\Scripts\python.exe -m ruff check .` -> `All checks passed!` (exit `0`)
  - `.venv\Scripts\python.exe -m pytest -v` -> `75 passed in 153.51s` (exit `0`)
- Frontend (`d:\AI_WEB_API\frontend`):
  - `npx tsc --noEmit` -> exit `0`
  - `npm run lint` (`eslint .`) -> exit `0`
  - `npm run build` (`next build`) -> exit `0`
  - `npx playwright test` -> `3 passed (20.1s)` (exit `0`)
