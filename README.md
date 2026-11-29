# WebChat Bridge

WebChat Bridge wraps a persistent Playwright browser session behind an **Anthropic Messages API (`/v1/messages`)** server, backed by a single-browser FIFO job queue, text-based tool-call protocol (`@@TOOL_CALL@@...@@END@@`), redacted JSONL logging with optional Google Drive / S3 sync, and a Next.js monitoring & control dashboard.

---

## Compliance & Terms of Service Notice

> **Important:**
> - This project is intended strictly for **personal, educational, and authorized testing use** (including full offline testing via `MOCK_MODE=true`).
> - Automating consumer web chat interfaces may violate the target provider's Terms of Service. Using an **official provider API** behind a standard HTTP proxy is the sanctioned production alternative.
> - WebChat Bridge **intentionally implements zero captcha-solving, fingerprint-spoofing, or anti-bot evasion**. When a login screen, captcha, or rate limit appears, the bridge pauses the queue, emits an alert, and waits for manual human resolution via an SSH-tunneled noVNC session.

---

## Architecture

```mermaid
flowchart LR
    Agent["Coding Agent (Claude Code / Anthropic SDK)"] -->|POST /v1/messages (AGENT_API_KEY)| API["FastAPI Backend (/v1/*)"]
    API --> Queue["FIFO Job Queue + Browser Lock"]
    Queue --> Builder["Prompt Builder + Tool Protocol"]
    Queue --> Driver["Playwright Driver (Persistent Profile + Xvfb)"]
    Driver <-->|UI Automation| WebChat["Target WebChat / Local Mock Site"]
    Queue --> LogStore["JSONL LogStore + Secret Redactor"]
    LogStore -->|Debounced Sync| Storage["Storage Backend (Local / Drive / S3)"]
    AdminUI["Next.js Dashboard (Vercel)"] -->|httpOnly Cookie Auth| Proxy["Next.js /api/bridge/* Proxy"]
    Proxy -->|ADMIN_API_KEY (server-only)| AdminAPI["FastAPI Admin API (/admin/*)"]
    AdminAPI --> Queue
    AdminAPI --> LogStore
    AdminAPI --> EventBus["SSE EventBus (/admin/events)"]
```

---

## Under-5-Minute Quickstart (`MOCK_MODE=true`)

Run the complete stack locally with the built-in deterministic mock chat server (no external account or API key required).

### Option A: Docker Compose (Recommended)

1. **Configure backend environment:**

   ```bash
   cd backend
   cp .env.example .env
   ```

   Edit `backend/.env` and set:

   ```dotenv
   MOCK_MODE=true
   START_LOCAL_MOCK=true
   HEADLESS=false
   ```

2. **Build and start the backend container:**

   ```bash
   docker compose up --build -d
   ```

   Wait until `curl -fsS http://localhost:8000/readyz` returns `200 OK`.

3. **Start the Next.js Admin Dashboard (in a second terminal):**

   ```bash
   cd frontend
   cp .env.example .env.local
   npm install
   npm run dev
   ```

4. **Open & test:**
   - Dashboard: [http://localhost:3000](http://localhost:3000) (default password in `frontend/.env.example`: `change-me-dashboard-password`)
   - Test `/v1/messages`:

     ```bash
     curl -fsS -X POST http://localhost:8000/v1/messages \
       -H "Content-Type: application/json" \
       -H "x-api-key: dev-agent-key-change-me" \
       -d '{"model":"web-bridge","max_tokens":256,"messages":[{"role":"user","content":"Hello from quickstart!"}]}'
     ```

---

### Option B: Bare Local Python + Next.js (No Docker — Mock, ChatGPT, or Gemini)

1. **Create and activate Python venv, install dependencies & Chromium:**

   ```bash
   cd backend
   python -m venv .venv
   # Linux/macOS: source .venv/bin/activate
   # Windows PowerShell: .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   playwright install chromium
   ```

2. **One-command local runner (`scripts/run_local.py`):**

   - **Local Mock Mode + Dashboard:**
     ```bash
     cd backend
     python scripts/run_local.py --site mock --with-frontend
     ```
   - **Local Gemini (`gemini.google.com`) or ChatGPT (`chatgpt.com`) via Chrome Extension (Recommended for Google Sign-In):**
     Uses your own signed-in Chrome browser via the `extension/` Manifest V3 connector (avoids Google's automated-browser sign-in block — see [Extension Setup](docs/EXTENSION_SETUP.md)):
     ```bash
     cd backend
     python scripts/run_local.py --driver extension --site gemini --with-frontend
     ```
   - **Local Gemini or ChatGPT via Playwright Chromium:**
     Opens a visible Playwright Chromium window on your machine (`backend/data/profile`):
     ```bash
     cd backend
     python scripts/run_local.py --site chatgpt --with-frontend
     ```
   You can also switch between `chatgpt`, `gemini`, and `mock` anytime from the **Controls → Runtime Configuration → Target Site** dropdown in the dashboard.

3. **Or start processes manually in separate terminals:**

   - **Terminal 1 (only for `MOCK_MODE=true`):**
     ```bash
     cd backend
     # Activate venv first (source .venv/bin/activate or .\.venv\Scripts\Activate.ps1)
     python scripts/mock_chat_site.py
     ```
   - **Terminal 2 (Backend):**
     ```bash
     cd backend
     # Activate venv first, then set MOCK_MODE=true (or TARGET_SITE=gemini), HEADLESS=true/false, DATA_DIR=./data in .env
     cp .env.example .env
     uvicorn app.main:app --host 0.0.0.0 --port 8000
     ```
   - **Terminal 3 (Dashboard):**
     ```bash
     cd frontend
     cp .env.example .env.local
     npm install
     npm run dev
     ```

---

## Documentation

- [Chrome Extension Setup](docs/EXTENSION_SETUP.md) — Load the Manifest V3 connector in Chrome to use your signed-in Gemini or ChatGPT session.
- [Deployment Guide](docs/DEPLOY.md) — Google Drive OAuth, Docker Compose + Caddy/nginx SSE config, Fly.io, SSH-tunneled noVNC login, and Vercel setup.
- [Claude Code Setup](docs/CLAUDE_CODE_SETUP.md) — `ANTHROPIC_*` environment variables, streaming/non-streaming `curl` checks, and limitations.
- [Architecture & Decisions](docs/DECISIONS.md) — Wire protocol mapping, tool-call security rules, secret redaction, and auth design.
- [Interface Plan](docs/PLAN.md) — Module contracts and endpoint schemas.

---

## Troubleshooting

| Symptom / Error | Likely Cause | Resolution |
|---|---|---|
| `bridge_state: "logged_out"` / HTTP `529` | Browser session expired or not yet authenticated | Tunnel to noVNC (`ssh -L 6080:127.0.0.1:6080 user@vps`), open `http://127.0.0.1:6080/vnc.html`, sign in manually, then click **Resume** in the Dashboard (or `POST /admin/resume`). |
| `bridge_state: "captcha"` / HTTP `529` | Target site presented a human verification challenge | Open noVNC over SSH tunnel, complete the verification manually, and click **Resume**. The bridge never auto-solves captchas. |
| Selector broke (`BrowserUnavailableError`) | Target web chat UI updated DOM selectors | Inspect the saved screenshot under `<DATA_DIR>/debug/` (or **Controls → Screenshot**), update the selector list in `<DATA_DIR>/sites.json` (overrides bundled `app/bridge/sites.json`), and click **Restart Browser**. |
| Google Drive sync `403` / `401` | Expired test-mode OAuth token, wrong `DRIVE_FILE_ID`, or missing `drive.file` scope | Re-run `python scripts/drive_auth.py`, update `GOOGLE_REFRESH_TOKEN` / `DRIVE_FILE_ID` in `.env`, restart backend, and click **Force Sync**. Chat requests continue working locally even if Drive fails. |
| Browser CORS error calling backend | Frontend calling backend directly, or `FRONTEND_ORIGIN` mismatch | Always use the Next.js `/api/bridge/*` proxy rather than calling `/admin/*` directly from the browser. Ensure `FRONTEND_ORIGIN` in `backend/.env` exactly matches the dashboard origin. |
| SSE stream hangs or disconnects (`/admin/events`, `/v1/messages`) | Reverse proxy buffering responses or short idle read timeout | Disable buffering in your reverse proxy (`flush_interval -1` in Caddy; `proxy_buffering off;` and `proxy_read_timeout 3600s;` in nginx). See [docs/DEPLOY.md](docs/DEPLOY.md). |
