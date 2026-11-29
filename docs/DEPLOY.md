# Deployment Guide — WebChat Bridge

This guide walks through deploying the **WebChat Bridge** backend (Docker Compose on a VPS or Fly.io), configuring **Google Drive OAuth** log persistence, completing **first-time manual browser login** via SSH-tunneled noVNC, and deploying the **Next.js Admin Dashboard** to Vercel.

---

## 1. Google Cloud Console Setup (Google Drive Log Persistence)

If you want `bridge_log.jsonl` backed up automatically to Google Drive (`STORAGE_BACKEND=drive`), set up an OAuth2 Desktop client restricted to the narrow `drive.file` scope (the app can only access the single file it creates):

1. Open [Google Cloud Console](https://console.cloud.google.com/) and create or select a project.
2. Enable the **Google Drive API**:
   - Navigate to **APIs & Services → Library**, search for **Google Drive API**, and click **Enable**.
3. Configure the **OAuth consent screen**:
   - Navigate to **APIs & Services → OAuth consent screen**.
   - Choose **External** (or **Internal** for Google Workspace), fill in an App name (e.g. `WebChat Bridge`), support email, and developer contact email.
   - Under **Scopes**, click **Add or Remove Scopes** and add `https://www.googleapis.com/auth/drive.file`.
   - Under **Test users** (while in Testing mode), add your own Google account email.
4. Create **OAuth 2.0 Client ID**:
   - Navigate to **APIs & Services → Credentials → Create Credentials → OAuth client ID**.
   - Set **Application type** to **Desktop app** and click **Create**.
   - Download the JSON file (e.g. `client_secret.json`). Keep this file out of git.
5. Run the helper script locally from `backend/` to authorize and create the initial Drive file:

```bash
cd backend
python scripts/drive_auth.py --client-secrets /path/to/client_secret.json
```

The script opens a browser window for OAuth consent, creates an empty `bridge_log.jsonl` in your Drive, and prints the exact environment lines to add to `backend/.env`:

```dotenv
STORAGE_BACKEND=drive
GOOGLE_CLIENT_ID=...
GOOGLE_CLIENT_SECRET=...
GOOGLE_REFRESH_TOKEN=...
DRIVE_FILE_ID=...
```

> **Note:** While your Google OAuth app is in **Testing** status, refresh tokens expire after 7 days unless you publish the app or re-run `scripts/drive_auth.py`.

---

## 2. Plain VPS Deployment (Docker Compose + HTTPS Reverse Proxy)

### 2.1 Prepare the Server and Environment

On an Ubuntu/Debian VPS (2+ GB RAM recommended for Chromium):

```bash
git clone <your-repo-url> webchat-bridge
cd webchat-bridge/backend
cp .env.example .env
```

Generate two distinct strong secrets (32+ chars) and set production values in `backend/.env`:

```bash
python3 -c 'import secrets; print("AGENT_API_KEY=sk-bridge-" + secrets.token_urlsafe(24)); print("ADMIN_API_KEY=sk-admin-" + secrets.token_urlsafe(24))'
```

Edit `backend/.env`:

```dotenv
ENV=production
DATA_DIR=/data
HEADLESS=false
MOCK_MODE=false
# Set to "chatgpt" or "gemini" (you can also switch at runtime in the Controls tab)
TARGET_SITE=chatgpt

AGENT_API_KEY=sk-bridge-...
ADMIN_API_KEY=sk-admin-...

# Set to your exact Vercel dashboard URL (no trailing slash)
FRONTEND_ORIGIN=https://your-dashboard.vercel.app
PUBLIC_BASE_URL=https://bridge.example.com

# Trust X-Forwarded-For only from your reverse proxy (default TRUST_PROXY=false uses --no-proxy-headers)
# When Caddy/nginx runs on the same host via Docker port mapping, include the Docker bridge gateway/CIDR if needed.
TRUST_PROXY=true
FORWARDED_ALLOW_IPS=127.0.0.1,172.16.0.0/12

# Enable noVNC temporarily for first-time manual login (localhost-only)
ENABLE_NOVNC=true
VNC_PASSWORD=replace-with-a-strong-vnc-password
```

> **Production Guard:** When `ENV=production`, the backend refuses to start if `AGENT_API_KEY` or `ADMIN_API_KEY` is empty, shorter than 16 characters, uses a `dev-`/`changeme` placeholder, or if both keys are identical.

Start the container:

```bash
cd backend
docker compose up -d --build
docker compose logs -f
```

`docker-compose.yml` binds both `127.0.0.1:8000` (API) and `127.0.0.1:6080` (noVNC) to localhost only, mounts the persistent volume `bridge_data:/data`, and sets `shm_size: "1gb"` for Chromium stability.

---

### 2.2 Reverse Proxy Snippets (Caddy or nginx)

Your reverse proxy MUST terminate TLS (HTTPS) and **disable response buffering** for SSE endpoints (`/admin/events` and `/v1/messages`).

#### Option A: Caddy (`/etc/caddy/Caddyfile`)

Caddy automatically obtains Let's Encrypt TLS certificates and supports SSE streaming when `flush_interval -1` is set:

```caddyfile
bridge.example.com {
    reverse_proxy 127.0.0.1:8000 {
        flush_interval -1
    }
}
```

Reload Caddy:

```bash
sudo systemctl reload caddy
```

#### Option B: nginx (`/etc/nginx/sites-available/webchat-bridge`)

Use dedicated `location` blocks (or server-wide proxy settings) with `proxy_buffering off` and long `proxy_read_timeout` for SSE endpoints (`/admin/events` and `/v1/messages`):

```nginx
server {
    listen 443 ssl http2;
    server_name bridge.example.com;

    ssl_certificate     /etc/letsencrypt/live/bridge.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/bridge.example.com/privkey.pem;

    client_max_body_size 4m;

    # SSE endpoints: disable all buffering so tokens & live events stream immediately
    location ~ ^/(admin/events|v1/messages)$ {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Connection "";

        proxy_buffering off;
        proxy_cache off;
        chunked_transfer_encoding on;
        add_header X-Accel-Buffering no;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 300s;
    }
}
```

Test and reload nginx:

```bash
sudo nginx -t && sudo systemctl reload nginx
```

---

## 3. First-Time Manual Login via SSH Tunnel + noVNC

The bridge uses a persistent Chromium profile at `/data/profile` and never attempts to bypass logins or captchas. Complete the initial login manually over an encrypted SSH tunnel:

1. Ensure `HEADLESS=false`, `ENABLE_NOVNC=true`, and `VNC_PASSWORD` is set in `backend/.env` (and the container is running).
2. From your **local machine**, open an SSH port-forward to port `6080`:

   ```bash
   ssh -L 6080:127.0.0.1:6080 user@your-vps-ip
   ```

3. Open `http://127.0.0.1:6080/vnc.html` in your local browser, click **Connect**, and enter your `VNC_PASSWORD`.
4. In the remote Chromium window:
   - Log into the target web chat site (`https://chatgpt.com` or your configured site).
   - Complete any MFA or human-verification prompt manually.
5. Resume the bridge queue if it auto-paused during login detection (either via the **Controls → Resume** button in the Admin Dashboard or via `curl`):

   ```bash
   curl -fsS -X POST https://bridge.example.com/admin/resume \
     -H "x-api-key: $ADMIN_API_KEY"
   ```

6. Verify session persistence across container restarts:

   ```bash
   # On the VPS
   cd webchat-bridge/backend
   docker compose restart
   sleep 10
   curl -fsS http://127.0.0.1:8000/readyz
   ```

   You should receive `HTTP 200` with `{"status":"ok",...}` (or check `/admin/status` to confirm `bridge_state: "ready"`).
7. Optionally disable noVNC (`ENABLE_NOVNC=false` in `.env` and `docker compose up -d`) once logged in; `/data/profile` remains persisted in the `bridge_data` volume.

---

## 4. Fly.io Deployment

`backend/fly.toml` provides a ready-to-customize Fly.io configuration (`[mounts]` on `/data`, `[[services]]` HTTP checks on `/healthz`, `2gb` VM memory).

1. Install `flyctl` and authenticate (`fly auth login`).
2. From `backend/`, inspect and customize `app` and `primary_region` in `fly.toml`.
3. Launch without deploying yet (if creating a new Fly app):

   ```bash
   cd backend
   fly launch --no-deploy --copy-config
   ```

4. Create the persistent volume in the same region (`primary_region`, e.g. `iad`):

   ```bash
   fly volumes create bridge_data --region iad --size 3
   ```

5. Set production secrets (including Drive OAuth secrets if using `STORAGE_BACKEND=drive`):

   ```bash
   fly secrets set \
     AGENT_API_KEY="sk-bridge-$(openssl rand -hex 24)" \
     ADMIN_API_KEY="sk-admin-$(openssl rand -hex 24)" \
     FRONTEND_ORIGIN="https://your-dashboard.vercel.app" \
     PUBLIC_BASE_URL="https://webchat-bridge.fly.dev" \
     ENABLE_NOVNC="true" \
     VNC_PASSWORD="replace-with-strong-vnc-password"
   ```

   If using Google Drive persistence, also set:

   ```bash
   fly secrets set \
     STORAGE_BACKEND="drive" \
     GOOGLE_CLIENT_ID="..." \
     GOOGLE_CLIENT_SECRET="..." \
     GOOGLE_REFRESH_TOKEN="..." \
     DRIVE_FILE_ID="..."
   ```

6. Deploy:

   ```bash
   fly deploy
   ```

7. Complete first-time login using Fly's encrypted WireGuard tunnel:

   ```bash
   fly proxy 6080:6080
   ```

   Then visit `http://127.0.0.1:6080/vnc.html` in your browser, log in, and run `POST /admin/resume`.

---

## 5. Vercel Deployment for the Admin Dashboard (`frontend/`)

The Next.js dashboard communicates with the FastAPI backend exclusively through server-side Next.js route handlers (`/api/bridge/*`). `BACKEND_ADMIN_KEY` is never exposed to the browser.

1. Import the repository into [Vercel](https://vercel.com/).
2. Set **Root Directory** to `frontend`.
3. Add the following **server-only** Environment Variables in Vercel Project Settings (do **not** prefix any with `NEXT_PUBLIC_`):

   | Variable | Example Value | Purpose |
   |---|---|---|
   | `BACKEND_URL` | `https://bridge.example.com` | Public HTTPS URL of your FastAPI backend (no trailing slash) |
   | `BACKEND_ADMIN_KEY` | `sk-admin-...` | Must match `ADMIN_API_KEY` on the backend |
   | `DASHBOARD_PASSWORD` | `strong-login-password` | Password entered at `/login` to access the dashboard |
   | `SESSION_SECRET` | `32+ random characters` | HS256 secret used to sign `httpOnly` session cookies |
   | `TRUST_PROXY` | `true` | Honors Vercel's `x-forwarded-for` header for login rate limiting (`false` locally) |

4. Deploy the Vercel project.
5. Copy the resulting Vercel URL (e.g. `https://webchat-bridge-ui.vercel.app`) and set it as `FRONTEND_ORIGIN` in your backend environment, then restart the backend.
