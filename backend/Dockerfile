FROM mcr.microsoft.com/playwright/python:v1.49.0-noble

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DEBIAN_FRONTEND=noninteractive

# Install virtual display, VNC/noVNC for manual first-time login, curl for healthchecks, and tini as PID 1
RUN apt-get update && apt-get install -y --no-install-recommends \
    xvfb \
    x11vnc \
    novnc \
    websockify \
    curl \
    tini \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# Copy backend code explicitly to avoid leaking local .venv or .env files
COPY app /app/app
COPY scripts /app/scripts
COPY pyproject.toml /app/pyproject.toml
COPY entrypoint.sh /app/entrypoint.sh

# Normalize line endings in case of Windows checkout and ensure executable permissions
RUN sed -i 's/\r$//' /app/entrypoint.sh \
    && chmod +x /app/entrypoint.sh \
    && mkdir -p /data /data/profile /data/debug

# API server listens on 8000.
# Port 6080 is used by noVNC when ENABLE_NOVNC=true and MUST only be bound to 127.0.0.1
# (e.g. via docker-compose ports "127.0.0.1:6080:6080" and accessed over an SSH tunnel).
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://localhost:8000/healthz || exit 1

ENTRYPOINT ["/usr/bin/tini", "-g", "--", "/app/entrypoint.sh"]
