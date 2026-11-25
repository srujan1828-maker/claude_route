# WebChat Bridge — Independent QA Acceptance Report

**Verifier:** `qa-tester` (independent verification; no backend or frontend source files modified)  
**Workspace:** `d:\AI_WEB_API`  
**Verified Commit:** `497d13b` (`fix: Phase D Loop 1 - resolve critical/high/medium/low findings across backend, frontend, infra`)  
**Date:** 2026-11-25 (Phase D Re-Verification Pass 1)  

---

## Summary Table (9 Acceptance Checks)

| Check | Description | Result | Notes |
|---|---|---|---|
| **Check 1** | Docker Compose (`MOCK_MODE=true`) & local startup (`/healthz`, `/readyz`) | **PARTIAL (Docker Blocked / Local PASS)** | `docker compose config --quiet` exited `0`, but Docker Desktop daemon is still offline on host (`open //./pipe/dockerDesktopLinuxEngine: The system cannot find the file specified`). Bare local startup (`127.0.0.1:18000` + `127.0.0.1:18099`) returned `200` on `/healthz` and `/readyz` (now including `"browser_alive": true`). |
| **Check 2** | `/v1/messages` with `tools` returns valid Anthropic `tool_use` (non-streaming & `stream: true` SSE) | **PASS** | Both non-streaming JSON and SSE stream returned `stop_reason: "tool_use"` with `toolu_*` ID and valid `read_file` input `{"path": "README.md"}`. |
| **Check 3** | Second `/v1/messages` with `tool_result` returns final text answer (`stop_reason: "end_turn"`) | **PASS** | Follow-up turn returned `200` with `stop_reason: "end_turn"` and text citing the `tool_result` payload. |
| **Check 4** | Auth isolation on `/v1/messages` (no key -> `401`; `ADMIN_API_KEY` -> `403`/`401`) | **PASS** | Missing key -> `401 authentication_error`; invalid key -> `401 authentication_error`; `ADMIN_API_KEY` -> `403 permission_error`. |
| **Check 5** | `bridge_log.jsonl` has 1 line per request and redacts secrets (`sk-test...`, `API_KEY=...`) | **PASS (Local)** | 4 valid JSON lines written for 4 `/v1/messages` requests; `sk-test1234567890abcdef`, **inline** `API_KEY=secret123` (previously Medium, now **FIXED**), and newline `API_KEY=secret456` all redacted to `[REDACTED]`. (Docker volume not verified due to Check 1 daemon block.) |
| **Check 6** | Drive sync (mocked) updates the same `file_id`, debounces writes, and failures never break chat | **PASS** | 3 rapid `LogStore.append` writes coalesced into 1 `PATCH .../files/fixed-drive-file-id?uploadType=media`; simulated `403` failure recorded `last_sync_status: "error"` without breaking appends/requests. |
| **Check 7** | Admin endpoints (`/admin/status`, `/admin/requests`, `/admin/stats`, `/admin/events`, `/admin/screenshot`) auth & functionality | **PASS** | All 5 required endpoints (plus `/admin/connection`) returned `200` with `ADMIN_API_KEY` and rejected missing (`401`) and `AGENT_API_KEY` (`403`). |
| **Check 8** | Frontend builds, logs in with `DASHBOARD_PASSWORD`, shows live status & live feed against local backend, zero `BACKEND_ADMIN_KEY` leaks | **PASS** | Production `next start` on `127.0.0.1:13000` wired to live FastAPI (`127.0.0.1:18000`) logged in, showed `Bridge status: Ready`, displayed live `job_finished` SSE event, showed request in `Requests` tab, passed `Test Connection`, and leaked `0` admin keys across 18 checked responses and DOM. |
| **Check 9** | Backend `ruff check .`, `pytest -v`; Frontend `tsc --noEmit`, `npm run lint`, `npm run build`, `npx playwright test` | **PASS** | `ruff`: 0 issues; `pytest`: 91/91 passed (`79` unit/API tests in `25.50s` + `12` Playwright browser tests in `tests/test_webchat.py`); `tsc`: 0 errors; `eslint`: 0 errors; `next build`: exit `0`; Playwright smoke suite: 3 passed (`43.3s`). |

---

## Phase D Loop 1 Fixes Verified

1. **Inline `KEY=value` secret redaction (`backend/app/storage/redaction.py:40-45`) — FIXED:**
   - Previously `[MEDIUM]` in QA Pass 0: mid-line `API_KEY=secret123` was missed by `^`-anchored `_ENV_ASSIGNMENT_PATTERN`.
   - Verified in live Check 5 on `497d13b`: `"Here is a secret sk-test1234567890abcdef and inline API_KEY=secret123 and env:\nAPI_KEY=secret456\nplease echo."` was logged in `bridge_log.jsonl` as `"Here is a secret [REDACTED] and inline API_KEY=[REDACTED] and env:\nAPI_KEY=[REDACTED]\nplease echo."`.
2. **Structured JSON logging on Uvicorn loggers (`backend/app/main.py:71-92`) — FIXED:**
   - Verified in live Check 1–7 output: `uvicorn.error` and `uvicorn.access` now emit single-line JSON logs with `_SecretRedactFilter` active.
3. **Browser liveness in `/readyz` (`backend/app/main.py:442-479`) — FIXED:**
   - Verified in live Check 1: `GET /readyz` now includes `"browser_alive": true`.

---

## Remaining Findings

### [HIGH / ENVIRONMENT BLOCKER]
1. **Docker Desktop daemon unavailable on verification host (Check 1 Docker container path unverified)**
   - **Scope:** `backend/docker-compose.yml`, `backend/Dockerfile`, `backend/entrypoint.sh`
   - **Observed Output (`docker info`):**
     ```text
     failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine; check if the path is correct and if the daemon is running: open //./pipe/dockerDesktopLinuxEngine: The system cannot find the file specified.
     ```
   - **Note:** `docker compose -f d:\AI_WEB_API\backend\docker-compose.yml config --quiet` passed (exit `0`). Container build/up (`Xvfb`, `entrypoint.sh`, and Docker volume `/data/bridge_log.jsonl`) requires starting Docker Desktop or running in a Linux/Docker CI runner.

### [LOW]
2. **Mock server default `log_level="info"` pipe-buffer risk when captured without draining**
   - **Scope:** `backend/scripts/mock_chat_site.py` (HTML polls `GET /mock/state` every 120ms)
   - **Detail:** Spawning `mock_chat_site.py` with an unconsumed `stdout=PIPE` deadlocks on Windows once `GET /mock/state` access logs fill the OS pipe buffer. Using `DEVNULL` or a log file avoids this; `backend/entrypoint.sh` writes to container stdout directly.

3. **Frontend `smoke.spec.ts` runs against an internal Node mock server rather than the real Python backend**
   - **Scope:** `frontend/playwright.config.ts:26`, `frontend/tests/smoke.spec.ts:8-203`
   - **Detail:** `npx playwright test` passes 3/3 using an in-test Node HTTP mock on port `18999`. Live integration against the real FastAPI backend was verified separately in Check 8 (`127.0.0.1:13000` -> `127.0.0.1:18000` -> `127.0.0.1:18099`).

---

## Detailed Observed Outputs per Check (`497d13b`)

### Check 1 — Docker Compose & Bare Local Startup
- `docker compose -f d:\AI_WEB_API\backend\docker-compose.yml config --quiet` -> exit `0` (`COMPOSE_CFG_EXIT:0`).
- `docker info` -> Docker Desktop Linux engine pipe not found on host.
- Bare local startup (`mock_chat_site.py` on `127.0.0.1:18099`, `uvicorn app.main:app` on `127.0.0.1:18000`, `MOCK_MODE=true`, `HEADLESS=true`, temp `DATA_DIR`):
  - `GET /healthz` -> `200 {'status': 'ok', 'version': '0.1.0'}`
  - `GET /readyz` -> `200 {'status': 'ready', 'bridge_state': 'ready', 'browser_alive': True, 'paused': False}`

### Check 2 — `/v1/messages` Tool Use (Non-Streaming & Streaming SSE)
- Request: `POST /v1/messages` with `tools=[read_file]` and message `'Please read "README.md"'`.
- Non-streaming response (`200 OK`):
  ```json
  {
    "id": "msg_1bdd48bb4cab449798d7bc4d",
    "type": "message",
    "role": "assistant",
    "model": "web-bridge",
    "content": [
      {"type": "text", "text": "Using tool read_file."},
      {"type": "tool_use", "id": "toolu_6b50c59338fb472ca4adb699", "name": "read_file", "input": {"path": "README.md"}}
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
- Request: `POST /v1/messages` containing assistant `tool_use` (`toolu_6b50c59338fb472ca4adb699`) and user `tool_result` (`"WebChat Bridge README verified successfully."`).
- Response (`200 OK`):
  ```json
  {
    "id": "msg_76f5cdacfd6d444eaaa959dc",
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
- No key -> `401`: `{'type': 'error', 'error': {'type': 'authentication_error', 'message': 'Missing API key'}}`
- Invalid key -> `401`: `{'type': 'error', 'error': {'type': 'authentication_error', 'message': 'Invalid API key'}}`
- `ADMIN_API_KEY` -> `403`: `{'type': 'error', 'error': {'type': 'permission_error', 'message': 'Admin key is not permitted on /v1 endpoints'}}`

### Check 5 — `bridge_log.jsonl` Integrity & Secret Redaction
- Enabled `log_full_prompts: true` via `PUT /admin/config` (`200 OK`), then sent `POST /v1/messages` with `"Here is a secret sk-test1234567890abcdef and inline API_KEY=secret123 and env:\nAPI_KEY=secret456\nplease echo."`.
- Observed `<DATA_DIR>/bridge_log.jsonl`:
  - `4` lines total matching the `4` `/v1/messages` requests; all `4` lines valid JSON.
  - None of `sk-test1234567890abcdef`, `secret123`, or `secret456` appeared anywhere in `bridge_log.jsonl`.
  - Recorded `request.last_user_text`:
    ```text
    Here is a secret [REDACTED] and inline API_KEY=[REDACTED] and env:
    API_KEY=[REDACTED]
    please echo.
    ```

### Check 6 — Mocked Google Drive Sync
- Tested `LogStore` + `DriveStorageBackend` with `httpx.MockTransport`:
  - 3 rapid `LogStore.append` calls with `debounce_seconds=0.15` coalesced into `1` `PATCH https://www.googleapis.com/upload/drive/v3/files/fixed-drive-file-id?uploadType=media` containing all 3 JSONL lines (same `file_id`, no `POST` file creation).
  - Simulated `403 Forbidden` Drive response transitioned `status().last_sync_status` to `"error"`, while `LogStore.append` succeeded cleanly without raising.
  - Confirmed by `backend/tests/test_drive.py` (9/9 passed).

### Check 7 — Admin Endpoints Auth & Functionality
- `GET /admin/status`: admin=`200`, missing=`401`, agent=`403`
- `GET /admin/requests`: admin=`200`, missing=`401`, agent=`403`
- `GET /admin/stats`: admin=`200`, missing=`401`, agent=`403`
- `GET /admin/connection`: admin=`200`, missing=`401`, agent=`403` (`ADMIN_API_KEY` absent from payload)
- `POST /admin/screenshot`: admin=`200` (`30448` bytes valid PNG), missing=`401`, agent=`403`
- `GET /admin/events`: admin=`200` (`text/event-stream`, emitted `event: bridge_event` `state_changed`), missing=`401`, agent=`403`

### Check 8 — Live Frontend Against Local Backend
- Built with `npm run build` (`BUILD_EXIT:0`), then started `next start -p 13000 -H 127.0.0.1` configured with `BACKEND_URL=http://127.0.0.1:18000`, `BACKEND_ADMIN_KEY`, `DASHBOARD_PASSWORD`, and `SESSION_SECRET`.
- Verified via headless Chromium Playwright:
  - Unauthenticated `/` redirected to `/login`.
  - Signed in with `DASHBOARD_PASSWORD` -> `/` showed `Bridge status: Ready`.
  - Opened **Live feed** tab and sent a live `POST /v1/messages` -> `job_finished` SSE event rendered in real time.
  - Opened **Requests** tab -> `"Live dashboard SSE verification"` visible in desktop table (`sm:hidden` mobile card layout verified separately).
  - Opened **Connect** tab -> clicked **Test Connection** -> `"End-to-end test succeeded"`.
  - Checked `18` browser-visible responses (HTML/JS/JSON) and full page DOM: `0` occurrences of `BACKEND_ADMIN_KEY`.

### Check 9 — Full Test & Static Analysis Suites
- Backend (`d:\AI_WEB_API\backend`):
  - `.venv\Scripts\python.exe -m ruff check .` -> `All checks passed!` (`RUFF_EXIT:0`)
  - `.venv\Scripts\python.exe -m pytest tests/test_admin_api.py tests/test_auth.py tests/test_drive.py tests/test_jobs.py tests/test_logstore.py tests/test_messages_api.py tests/test_prompt_builder.py tests/test_tool_protocol.py -v` -> `79 passed in 25.50s` (`UNIT_PYTEST_EXIT:0`)
  - `.venv\Scripts\python.exe -m pytest tests/test_webchat.py -v` -> `12 passed in 319.21s` (`WEBCHAT_PYTEST_EXIT:0`) — **91/91 backend tests passed**
- Frontend (`d:\AI_WEB_API\frontend`):
  - `npx tsc --noEmit` -> exit `0` (`TSC_EXIT:0`)
  - `npm run lint` (`eslint .`) -> exit `0` (`LINT_EXIT:0`)
  - `npm run build` (`next build`) -> exit `0` (`BUILD_EXIT:0`)
  - `npx playwright test` -> `3 passed (43.3s)` (`PW_EXIT:0`)
