# WebChat Bridge — Independent QA Acceptance Report

**Verifier:** `qa-tester` (independent verification; no backend or frontend source files modified)  
**Workspace:** `d:\AI_WEB_API`  
**Verified Baseline:** Commit `9678117` + final Loop 3 / Phase E working-tree updates (`admin.py`, `test_admin_api.py`, `api.ts`, `RequestsTab.tsx`, `smoke.spec.ts`, `README.md`, `docs/DEPLOY.md`, `backend/.env.example`)  
**Date:** 2026-11-25 (Final Pass 2 / Loop 3 / Phase E QA Update)  

---

## Overall Verdict

- **Code & Functional Quality:** **0 Critical, 0 High, 0 Medium code findings remain.**
- **Checks 2, 3, 4, 5 (Local), 6, 7, 8, 9:** **PASS**
- **Check 1 (Docker / Local Startup):** **PARTIAL** — `docker compose -f d:\AI_WEB_API\backend\docker-compose.yml config --quiet` passed (`exit 0`), and bare local startup (`127.0.0.1:18000` + `127.0.0.1:18099`) **PASSED** (`/healthz` `200`, `/readyz` `200`), while Docker container build/up and `/data` volume execution remain **unverified on this host** because Docker Desktop daemon is offline (`open //./pipe/dockerDesktopLinuxEngine: The system cannot find the file specified`).

---

## Summary Table (9 Acceptance Checks)

| Check | Description | Result | Notes |
|---|---|---|---|
| **Check 1** | Docker Compose (`MOCK_MODE=true`) & local startup (`/healthz`, `/readyz`) | **PARTIAL (Docker Unverified / Local PASS)** | `docker compose config --quiet` exited `0`, but Docker Desktop daemon is offline on the verification host. Bare local startup (`127.0.0.1:18000` + `127.0.0.1:18099`) returned `200` on `/healthz` and `/readyz` (`browser_alive: true`). |
| **Check 2** | `/v1/messages` with `tools` returns valid Anthropic `tool_use` (non-streaming & `stream: true` SSE) | **PASS** | Both non-streaming JSON and SSE stream returned `stop_reason: "tool_use"` with `toolu_*` ID and valid `read_file` input `{"path": "README.md"}`. |
| **Check 3** | Second `/v1/messages` with `tool_result` returns final text answer (`stop_reason: "end_turn"`) | **PASS** | Follow-up turn returned `200` with `stop_reason: "end_turn"` and text citing the `tool_result` payload. |
| **Check 4** | Auth isolation on `/v1/messages` (no key -> `401`; `ADMIN_API_KEY` -> `403`/`401`) | **PASS** | Missing key -> `401 authentication_error`; invalid key -> `401 authentication_error`; `ADMIN_API_KEY` -> `403 permission_error`. |
| **Check 5** | `bridge_log.jsonl` has 1 line per request and redacts secrets (`sk-test...`, `API_KEY=...`) | **PASS (Local)** | 4 valid JSON lines written for 4 `/v1/messages` requests; `sk-test1234567890abcdef`, inline `API_KEY=secret123`, and newline `API_KEY=secret456` all redacted to `[REDACTED]`. (Docker volume `/data/bridge_log.jsonl` unverified due to Check 1 daemon unavailability.) |
| **Check 6** | Drive sync (mocked) updates the same `file_id`, debounces writes, and failures never break chat | **PASS** | 3 rapid `LogStore.append` writes coalesced into 1 `PATCH .../files/fixed-drive-file-id?uploadType=media`; simulated `403` failure recorded `last_sync_status: "error"` without breaking appends/requests. |
| **Check 7** | Admin endpoints (`/admin/status`, `/admin/requests`, `/admin/stats`, `/admin/events`, `/admin/screenshot`) auth & functionality | **PASS** | All 5 required endpoints (plus `/admin/connection`) returned `200` with `ADMIN_API_KEY` and rejected missing (`401`) and `AGENT_API_KEY` (`403`). |
| **Check 8** | Frontend builds, logs in with `DASHBOARD_PASSWORD`, shows live status & live feed against local backend, zero `BACKEND_ADMIN_KEY` leaks | **PASS** | Production `next start` on `127.0.0.1:13000` wired to live FastAPI (`127.0.0.1:18000`) logged in, showed `Bridge status: Ready`, displayed live `job_finished` SSE event, showed request in `Requests` tab, passed `Test Connection`, and leaked `0` admin keys across 18 checked responses and DOM. |
| **Check 9** | Backend `ruff check .`, `pytest -v`; Frontend `tsc --noEmit`, `npm run lint`, `npm run build`, `npx playwright test` | **PASS** | Re-run on final working tree: `ruff`: 0 issues; `pytest`: **93/93 passed** (`80` non-Playwright tests in `7.50s` + `13` Playwright browser tests in `tests/test_webchat.py` in `69.43s`); `tsc`: 0 errors; `eslint`: 0 errors; `next build`: exit `0` (`9678117` + rebuilt `.next` verified); Playwright smoke suite (incl. Loop 3 drawer race regression): `3 passed (9.6s)`. |

---

## Verified Fixes Across Pass 1, Pass 2, Loop 3 & Phase E

- **Secret Redaction & JSON Logging (`backend/app/storage/redaction.py`, `backend/app/main.py`):** Inline and line-start `KEY=value` secrets plus `sk-*` tokens redacted to `[REDACTED]`; `uvicorn.error` and `uvicorn.access` emit single-line JSON logs with `_SecretRedactFilter`.
- **Health & Error Handling (`backend/app/main.py`, `backend/app/api/admin.py`, `backend/app/bridge/webchat.py`):** `/readyz` reports `browser_alive`; `POST /admin/restart-browser` catches `BrowserUnavailableError` and returns structured `503` JSON (`test_admin_controls_and_config` verified).
- **Drive/LogStore Concurrency (`backend/app/storage/logstore.py`, `backend/app/storage/drive.py`):** `_DebouncedRemoteBackend` coordinates reads with `LogStore.file_lock` under `asyncio.to_thread` (`test_drive_coordinates_reads_with_logstore_file_lock` passing).
- **Frontend Auth, Error Surfacing, & Drawer Race (`frontend/src/app/api/auth/login/route.ts`, `frontend/src/lib/api.ts`, `frontend/src/components/RequestsTab.tsx`, `frontend/tests/smoke.spec.ts`):** `TRUST_PROXY` gating + global burst cap on login; `409` `detail` surfaced; `RequestsTab.openDetail()` guarded with `selectedIdRef` + `AbortController` and covered by delayed-response regression test in `smoke.spec.ts` (`3/3` passing).
- **Quickstart & `.env.example` Audit (Phase E):** Verified clean-clone README Option B workflow and all `36/36` `backend/.env.example` + `5/5` `frontend/.env.example` variables; `README.md`, `docs/DEPLOY.md`, and `backend/.env.example` updated (`ALLOW_NOPW_VNC=false`, `TRUST_PROXY=true` in Vercel table, `.venv` activation reminder).

---

## Remaining Unverified Item (Environment Blocker Only)

- **Docker container build & runtime (`Check 1` container execution & `Check 5` Docker volume path `/data/bridge_log.jsonl`):**
  - **Scope:** `backend/docker-compose.yml`, `backend/Dockerfile`, `backend/entrypoint.sh`
  - **Blocker (`docker info`):**
    ```text
    failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine; check if the path is correct and if the daemon is running: open //./pipe/dockerDesktopLinuxEngine: The system cannot find the file specified.
    ```
  - **Status:** `docker compose -f d:\AI_WEB_API\backend\docker-compose.yml config --quiet` passed (exit `0`). Container image build, `Xvfb` / `entrypoint.sh` startup, and `/data` volume persistence require running on a host with an active Docker daemon.

---

## Final Verification Outputs (Post Loop 3 / Phase E Edits)

### Check 9 — Backend (`d:\AI_WEB_API\backend`)
- `.venv\Scripts\python.exe -m ruff check .` -> `All checks passed!` (`RUFF_EXIT:0`)
- `.venv\Scripts\python.exe -m pytest --ignore=tests/test_webchat.py -v` -> `80 passed in 7.50s` (`UNIT_PYTEST_EXIT:0`)
- `.venv\Scripts\python.exe -m pytest tests/test_webchat.py -v` -> `13 passed in 69.43s (0:01:09)` (`WEBCHAT_PYTEST_EXIT:0`)
- **Total Backend Tests:** **93/93 passed**

### Check 9 — Frontend (`d:\AI_WEB_API\frontend`)
- `npx tsc --noEmit` -> exit `0` (`TSC_EXIT:0`)
- `npm run lint` (`eslint .`) -> exit `0` (`LINT_EXIT:0`)
- `npx playwright test` -> `3 passed (9.6s)` (`PW_EXIT:0`)

### Checks 1–8 — Live Local End-to-End (`9678117`, `127.0.0.1:18000` / `18099` / `13000`)
- **Check 1:** `GET /healthz` -> `200 {'status': 'ok', 'version': '0.1.0'}`; `GET /readyz` -> `200 {'status': 'ready', 'bridge_state': 'ready', 'browser_alive': True, 'paused': False}`
- **Check 2:** Non-streaming `POST /v1/messages` -> `200` `stop_reason: "tool_use"` (`toolu_*`, `read_file` `{"path": "README.md"}`); `stream: true` -> `200 text/event-stream` (`message_start`, `ping`, `content_block_start`, `content_block_delta`, `content_block_stop`, `message_delta` `stop_reason: "tool_use"`, `message_stop`)
- **Check 3:** Follow-up `tool_result` -> `200`, `stop_reason: "end_turn"`
- **Check 4:** Missing/invalid key -> `401 authentication_error`; `ADMIN_API_KEY` -> `403 permission_error`
- **Check 5:** `bridge_log.jsonl` had `4` valid JSON lines; `sk-test1234567890abcdef`, inline `API_KEY=secret123`, and newline `API_KEY=secret456` redacted to `[REDACTED]`
- **Check 6:** Mocked Drive sync coalesced `3` appends into `1` `PATCH .../files/fixed-drive-file-id?uploadType=media`; `403` failure recorded `last_sync_status: "error"` without breaking appends/requests
- **Check 7:** `/admin/status`, `/admin/requests`, `/admin/stats`, `/admin/connection`, `/admin/events` (SSE), `/admin/screenshot` (`30453`B PNG) -> `200` with `ADMIN_API_KEY`, `401` missing, `403` `AGENT_API_KEY`
- **Check 8:** Live `next start` (`13000`) against live FastAPI (`18000`) + mock (`18099`) logged in, displayed `Bridge status: Ready`, rendered live `job_finished` SSE event, showed request in `Requests`, passed `Test Connection`, and leaked `0` `BACKEND_ADMIN_KEY` across `18` checked responses + DOM (`CHECK8_EXIT:0`)
