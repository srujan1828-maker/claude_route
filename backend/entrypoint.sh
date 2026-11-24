#!/usr/bin/env bash
set -euo pipefail

DATA_DIR="${DATA_DIR:-/data}"
HEADLESS="${HEADLESS:-false}"
ENABLE_NOVNC="${ENABLE_NOVNC:-false}"
VNC_PASSWORD="${VNC_PASSWORD:-}"
MOCK_MODE="${MOCK_MODE:-false}"
START_LOCAL_MOCK="${START_LOCAL_MOCK:-true}"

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
        else
            echo "WARNING: ENABLE_NOVNC=true with empty VNC_PASSWORD; binding localhost-only without password." >&2
            X11VNC_ARGS+=(-nopw)
        fi

        x11vnc "${X11VNC_ARGS[@]}" >/dev/null 2>&1 &
        websockify --web=/usr/share/novnc/ 127.0.0.1:6080 localhost:5900 >/dev/null 2>&1 &
    fi
fi

if [ "${MOCK_MODE,,}" = "true" ] && [ "${START_LOCAL_MOCK,,}" = "true" ]; then
    python /app/scripts/mock_chat_site.py &
    MOCK_READY=0
    for _ in $(seq 1 50); do
        if curl -fsS http://127.0.0.1:8099/ >/dev/null 2>&1; then
            MOCK_READY=1
            break
        fi
        sleep 0.2
    done
    if [ "$MOCK_READY" -ne 1 ]; then
        echo "ERROR: Local mock chat site failed to become ready on port 8099." >&2
        exit 1
    fi
fi

exec uvicorn app.main:app --host "${HOST:-0.0.0.0}" --port "${PORT:-8000}"
