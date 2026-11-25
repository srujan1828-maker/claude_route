#!/usr/bin/env bash
set -euo pipefail

ENV="${ENV:-development}"
DATA_DIR="${DATA_DIR:-/data}"
HEADLESS="${HEADLESS:-false}"
ENABLE_NOVNC="${ENABLE_NOVNC:-false}"
VNC_PASSWORD="${VNC_PASSWORD:-}"
ALLOW_NOPW_VNC="${ALLOW_NOPW_VNC:-false}"
MOCK_MODE="${MOCK_MODE:-false}"
START_LOCAL_MOCK="${START_LOCAL_MOCK:-true}"
MOCK_SITE_URL="${MOCK_SITE_URL:-http://127.0.0.1:8099}"
TRUST_PROXY="${TRUST_PROXY:-false}"
FORWARDED_ALLOW_IPS="${FORWARDED_ALLOW_IPS:-127.0.0.1}"

mkdir -p "$DATA_DIR" "$DATA_DIR/profile" "$DATA_DIR/debug"

if [ "${HEADLESS,,}" = "false" ]; then
    rm -f /tmp/.X99-lock /tmp/.X11-unix/X99
    Xvfb :99 -screen 0 1280x800x24 -ac >/dev/null 2>&1 &
    export DISPLAY=:99

    for _ in $(seq 1 30); do
        if [ -S /tmp/.X11-unix/X99 ]; then
            break
        fi
        sleep 0.2
    done

    if [ "${ENABLE_NOVNC,,}" = "true" ] || [ -n "$VNC_PASSWORD" ]; then
        X11VNC_ARGS=(-display :99 -localhost -rfbport 5900 -forever -shared -quiet)
        if [ -n "$VNC_PASSWORD" ]; then
            x11vnc -storepasswd "$VNC_PASSWORD" /tmp/vnc_passwd >/dev/null
            chmod 600 /tmp/vnc_passwd
            X11VNC_ARGS+=(-rfbauth /tmp/vnc_passwd)
        elif [ "${ENV,,}" = "production" ] && [ "${ALLOW_NOPW_VNC,,}" != "true" ]; then
            echo "WARNING: ENABLE_NOVNC=true with empty VNC_PASSWORD in ENV=production; refusing passwordless VNC (set VNC_PASSWORD or ALLOW_NOPW_VNC=true)." >&2
            exit 1
        else
            echo "WARNING: ENABLE_NOVNC=true with empty VNC_PASSWORD; binding localhost-only without password." >&2
            X11VNC_ARGS+=(-nopw)
        fi

        x11vnc "${X11VNC_ARGS[@]}" >/dev/null 2>&1 &
        websockify --web=/usr/share/novnc/ 127.0.0.1:6080 localhost:5900 >/dev/null 2>&1 &
    fi
fi

if [ "${MOCK_MODE,,}" = "true" ] && [ "${START_LOCAL_MOCK,,}" = "true" ]; then
    MOCK_PORT="$(python -c 'import os, urllib.parse; u = urllib.parse.urlparse(os.environ.get("MOCK_SITE_URL", "http://127.0.0.1:8099")); print(u.port or 8099)')"
    python /app/scripts/mock_chat_site.py --host 127.0.0.1 --port "$MOCK_PORT" &
    MOCK_READY=0
    for _ in $(seq 1 50); do
        if curl -fsS "http://127.0.0.1:${MOCK_PORT}/" >/dev/null 2>&1; then
            MOCK_READY=1
            break
        fi
        sleep 0.2
    done
    if [ "$MOCK_READY" -ne 1 ]; then
        echo "ERROR: Local mock chat site failed to become ready on port ${MOCK_PORT}." >&2
        exit 1
    fi
fi

UVICORN_PROXY_ARGS=(--no-proxy-headers)
if [ "${TRUST_PROXY,,}" = "true" ]; then
    UVICORN_PROXY_ARGS=(--proxy-headers --forwarded-allow-ips "$FORWARDED_ALLOW_IPS")
fi

exec uvicorn app.main:app --host "${HOST:-0.0.0.0}" --port "${PORT:-8000}" "${UVICORN_PROXY_ARGS[@]}"
