# Chrome Extension Connector Setup

Use the **WebChat Bridge Connector** Chrome Extension (`extension/`) when you want WebChat Bridge to drive your **own signed-in Google Chrome** (`gemini.google.com` or `chatgpt.com`) instead of Playwright's automated Chromium binary.

This avoids Google's `"This browser or app may not be secure"` sign-in block because you log in normally as yourself in Chrome.

---

## 1. Load the Extension in Chrome

1. Open Google Chrome and navigate to `chrome://extensions`.
2. Toggle **Developer mode** ON (top right).
3. Click **Load unpacked** and select `d:\AI_WEB_API\extension` (or `<repo>/extension`).
4. Pin **WebChat Bridge Connector** to your Chrome toolbar.

---

## 2. Start the Backend in Extension Mode

From `backend/`:

```powershell
cd d:\AI_WEB_API\backend
.\.venv\Scripts\python.exe scripts\run_local.py --driver extension --site gemini --with-frontend
```

*(Or set `DRIVER_MODE=extension` and `TARGET_SITE=gemini` in `backend/.env` when running `uvicorn app.main:app`.)*

---

## 3. Connect Your Chrome Tab

1. Open `https://gemini.google.com/app` (or `https://chatgpt.com/`) in Chrome and sign in normally with your account.
2. Click the **WebChat Bridge Connector** extension icon in Chrome:
   - **Backend URL:** `http://127.0.0.1:8000` (or your HTTPS deployed URL)
   - **Extension / Admin Key:** matches `EXTENSION_KEY` or `ADMIN_API_KEY` (`dev-admin-key-change-me` locally)
   - **Target Site:** `gemini` (or `chatgpt`)
3. Click **Save & Connect**. The badge changes to **Connected (ready)**.

---

## 4. Verify & Use with Claude Code

- Open `http://localhost:3000` → **Overview** should show **Ready** (`Site: gemini`).
- Go to **Connect → Test Connection** to run a live prompt through your Chrome Gemini tab!
- Point Claude Code at `http://localhost:8000`:
  ```powershell
  $env:ANTHROPIC_BASE_URL = "http://localhost:8000"
  $env:ANTHROPIC_AUTH_TOKEN = "dev-agent-key-change-me"
  $env:ANTHROPIC_MODEL = "web-bridge"
  $env:ANTHROPIC_SMALL_FAST_MODEL = "web-bridge"
  claude
  ```
