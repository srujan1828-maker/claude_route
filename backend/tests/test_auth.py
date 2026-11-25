"""Tests for auth, key rotation, production secrets, CORS, body limits, and rate limits."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from app.auth import KeyManager
from app.config import RuntimeConfigManager, Settings, validate_production_secrets
from app.main import JsonLogFormatter, _SecretRedactFilter, create_app
from app.models import RuntimeConfigPatch, StorageSyncStatus


class _StubDriver:
    def get_state(self) -> dict[str, Any]:
        return {
            "bridge_state": "ready",
            "browser_alive": True,
            "last_error": None,
            "target_site": "mock",
            "current_url": "http://127.0.0.1:8099",
        }

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None


class _StubJobManager:
    def status(self) -> dict[str, Any]:
        return {
            "queue_length": 0,
            "current_job": None,
            "paused": False,
            "last_successful_reply_at": None,
        }

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None


class _StubLogStore:
    def query(self, **kwargs: Any) -> dict[str, Any]:
        return {"items": [], "next_cursor": None, "total": 0}


class _StubStorage:
    def status(self) -> StorageSyncStatus:
        return StorageSyncStatus(backend="local", last_sync_status="idle")

    async def shutdown(self) -> None:
        return None


def _make_test_app(tmp_path: Path, **setting_overrides: Any):
    defaults = {
        "DATA_DIR": tmp_path,
        "AGENT_API_KEY": "agent-test-secret-key-12345",
        "ADMIN_API_KEY": "admin-test-secret-key-12345",
        "FRONTEND_ORIGIN": "https://dash.example.com",
        "RATE_LIMIT_AGENT": "100/minute",
        "RATE_LIMIT_ADMIN": "100/minute",
    }
    defaults.update(setting_overrides)
    settings = Settings(**defaults)
    app = create_app(settings)
    app.state.driver = _StubDriver()
    app.state.job_manager = _StubJobManager()
    app.state.log_store = _StubLogStore()
    app.state.storage_backend = _StubStorage()
    return app


def test_validate_production_secrets_allows_dev_defaults(tmp_path: Path) -> None:
    settings = Settings(ENV="development", DATA_DIR=tmp_path)
    validate_production_secrets(settings)


@pytest.mark.parametrize(
    ("agent_key", "admin_key"),
    [
        ("", "valid-admin-secret-key-12345"),
        ("valid-agent-secret-key-12345", ""),
        ("short-key", "valid-admin-secret-key-12345"),
        ("valid-agent-secret-key-12345", "short-key"),
        ("dev-agent-key-1234567890", "valid-admin-secret-key-12345"),
        ("valid-agent-secret-key-12345", "dev-admin-key-1234567890"),
        ("changeme", "valid-admin-secret-key-12345"),
        ("valid-agent-secret-key-12345", "ChangeMe"),
        ("identical-production-secret-key", "identical-production-secret-key"),
    ],
)
def test_validate_production_secrets_rejects_weak_keys(
    tmp_path: Path,
    agent_key: str,
    admin_key: str,
) -> None:
    settings = Settings(
        ENV="production",
        DATA_DIR=tmp_path,
        AGENT_API_KEY=agent_key,
        ADMIN_API_KEY=admin_key,
    )
    with pytest.raises(ValueError):
        validate_production_secrets(settings)


def test_validate_production_secrets_accepts_distinct_strong_keys(tmp_path: Path) -> None:
    settings = Settings(
        ENV="production",
        DATA_DIR=tmp_path,
        AGENT_API_KEY="prod-agent-secret-key-0001",
        ADMIN_API_KEY="prod-admin-secret-key-0002",
    )
    validate_production_secrets(settings)


def test_key_manager_rotation_and_persistence(tmp_path: Path) -> None:
    km1 = KeyManager("initial-agent-key-1234", "admin-key-12345678", tmp_path)
    assert km1.matches_agent_key("initial-agent-key-1234")
    assert not km1.matches_agent_key("wrong-key")

    new_key = km1.rotate_agent_key()
    assert new_key.startswith("sk-bridge-")
    assert km1.matches_agent_key(new_key)
    assert not km1.matches_agent_key("initial-agent-key-1234")

    key_file = tmp_path / "agent_key.txt"
    assert key_file.exists()
    assert key_file.read_text(encoding="utf-8").strip() == new_key
    if os.name == "posix":
        assert (key_file.stat().st_mode & 0o777) == 0o600

    # Reload from disk overrides initial env key
    km2 = KeyManager("initial-agent-key-1234", "admin-key-12345678", tmp_path)
    assert km2.agent_key == new_key
    assert km2.matches_agent_key(new_key)
    assert not km2.matches_agent_key("initial-agent-key-1234")


def test_auth_scope_isolation_and_error_format(tmp_path: Path) -> None:
    app = _make_test_app(tmp_path)
    with TestClient(app) as client:
        # Missing key -> 401 Anthropic error
        r1 = client.get("/v1/models")
        assert r1.status_code == 401
        assert r1.json()["type"] == "error"
        assert r1.json()["error"]["type"] == "authentication_error"

        r2 = client.get("/admin/status")
        assert r2.status_code == 401
        assert r2.json()["type"] == "error"
        assert r2.json()["error"]["type"] == "authentication_error"

        # Invalid key -> 401
        r3 = client.get("/v1/models", headers={"x-api-key": "totally-wrong-key"})
        assert r3.status_code == 401
        assert r3.json()["error"]["type"] == "authentication_error"

        # Admin key on /v1/* -> 403 permission_error
        r4 = client.get(
            "/v1/models",
            headers={"Authorization": "Bearer admin-test-secret-key-12345"},
        )
        assert r4.status_code == 403
        assert r4.json()["type"] == "error"
        assert r4.json()["error"]["type"] == "permission_error"

        # Agent key on /admin/* -> 403 permission_error
        r5 = client.get(
            "/admin/status",
            headers={"x-api-key": "agent-test-secret-key-12345"},
        )
        assert r5.status_code == 403
        assert r5.json()["type"] == "error"
        assert r5.json()["error"]["type"] == "permission_error"

        # Valid agent key via x-api-key or Bearer works on /v1/models
        agent_hdr = {"x-api-key": "agent-test-secret-key-12345"}
        assert client.get("/v1/models", headers=agent_hdr).status_code == 200
        assert (
            client.get(
                "/v1/models",
                headers={"Authorization": "Bearer agent-test-secret-key-12345"},
            ).status_code
            == 200
        )

        # Valid admin key via Bearer works on /admin/status
        assert (
            client.get(
                "/admin/status",
                headers={"Authorization": "Bearer admin-test-secret-key-12345"},
            ).status_code
            == 200
        )


def test_body_size_limit_returns_413(tmp_path: Path) -> None:
    app = _make_test_app(tmp_path, MAX_BODY_BYTES=64)
    with TestClient(app) as client:
        oversized = json.dumps(
            {"model": "web-bridge", "messages": [{"role": "user", "content": "x" * 200}]}
        )
        resp = client.post(
            "/v1/messages",
            content=oversized,
            headers={
                "x-api-key": "agent-test-secret-key-12345",
                "content-type": "application/json",
            },
        )
        assert resp.status_code == 413
        body = resp.json()
        assert body["type"] == "error"
        assert body["error"]["type"] == "request_too_large"


@pytest.mark.asyncio
async def test_chunked_body_size_limit_returns_413(tmp_path: Path) -> None:
    app = _make_test_app(tmp_path, MAX_BODY_BYTES=64)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    serve_task = asyncio.create_task(server.serve())
    try:
        while not server.started:
            await asyncio.sleep(0.02)

        async def _chunked_body():
            yield b'{"model":"web-bridge","messages":[{"role":"user","content":"'
            yield b"a" * 128
            yield b'"}]}'

        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=5.0) as client:
            resp = await client.post(
                "/v1/messages",
                content=_chunked_body(),
                headers={
                    "x-api-key": "agent-test-secret-key-12345",
                    "content-type": "application/json",
                },
            )
            assert resp.status_code == 413
            body = resp.json()
            assert body["type"] == "error"
            assert body["error"]["type"] == "request_too_large"
    finally:
        server.should_exit = True
        await serve_task


def test_cors_strict_scoping(tmp_path: Path) -> None:
    app = _make_test_app(tmp_path, FRONTEND_ORIGIN="https://dash.example.com")
    with TestClient(app) as client:
        # Allowed origin preflight on /admin/*
        pre_ok = client.options(
            "/admin/status",
            headers={
                "Origin": "https://dash.example.com",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "x-api-key",
            },
        )
        assert pre_ok.status_code == 204
        assert pre_ok.headers.get("access-control-allow-origin") == "https://dash.example.com"
        assert "access-control-allow-credentials" not in pre_ok.headers

        # Disallowed origin preflight on /admin/*
        pre_bad = client.options(
            "/admin/status",
            headers={
                "Origin": "https://evil.example.com",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert pre_bad.status_code == 403
        assert "access-control-allow-origin" not in pre_bad.headers

        # Allowed origin on /healthz gets CORS header
        health_ok = client.get("/healthz", headers={"Origin": "https://dash.example.com"})
        assert health_ok.status_code == 200
        assert health_ok.headers.get("access-control-allow-origin") == "https://dash.example.com"

        # /v1/* must NEVER expose CORS headers even for FRONTEND_ORIGIN
        v1_resp = client.get(
            "/v1/models",
            headers={
                "Origin": "https://dash.example.com",
                "x-api-key": "agent-test-secret-key-12345",
            },
        )
        assert v1_resp.status_code == 200
        assert "access-control-allow-origin" not in v1_resp.headers


def test_rate_limiting_returns_429_anthropic_error(tmp_path: Path) -> None:
    app = _make_test_app(tmp_path, RATE_LIMIT_AGENT="2/minute")
    headers = {"x-api-key": "agent-test-secret-key-12345"}
    with TestClient(app) as client:
        assert client.get("/v1/models", headers=headers).status_code == 200
        assert client.get("/v1/models", headers=headers).status_code == 200
        limited = client.get("/v1/models", headers=headers)
        assert limited.status_code == 429
        body = limited.json()
        assert body["type"] == "error"
        assert body["error"]["type"] == "rate_limit_error"


def test_rate_limiting_unrecognized_keys_fallback_to_ip(tmp_path: Path) -> None:
    app = _make_test_app(tmp_path, RATE_LIMIT_AGENT="2/minute")
    with TestClient(app) as client:
        r1 = client.get("/v1/models", headers={"x-api-key": "fake-attacker-key-1"})
        r2 = client.get("/v1/models", headers={"x-api-key": "fake-attacker-key-2"})
        r3 = client.get("/v1/models", headers={"x-api-key": "fake-attacker-key-3"})
        assert r1.status_code == 401
        assert r2.status_code == 401
        assert r3.status_code == 429
        assert r3.json()["error"]["type"] == "rate_limit_error"


def test_runtime_config_manager_persistence(tmp_path: Path) -> None:
    persist_path = tmp_path / "runtime_config.json"
    settings = Settings(DATA_DIR=tmp_path, REPLY_TIMEOUT_SECONDS=120, LOG_FULL_PROMPTS=False)
    mgr = RuntimeConfigManager(settings=settings, persist_path=persist_path)
    assert mgr.get().reply_timeout_seconds == 120
    assert mgr.get().log_full_prompts is False

    updated = mgr.update(RuntimeConfigPatch(reply_timeout_seconds=240, log_full_prompts=True))
    assert updated.reply_timeout_seconds == 240
    assert updated.log_full_prompts is True

    mgr_reloaded = RuntimeConfigManager(settings=settings, persist_path=persist_path)
    assert mgr_reloaded.get().reply_timeout_seconds == 240
    assert mgr_reloaded.get().log_full_prompts is True


def test_json_log_formatter_redacts_secrets() -> None:
    formatter = JsonLogFormatter()
    record = logging.LogRecord(
        name="app.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Header Authorization: Bearer supersecretvalue123456 and sk-bridge-secret12345",
        args=(),
        exc_info=None,
    )
    formatted = formatter.format(record)
    parsed = json.loads(formatted)
    assert "supersecretvalue123456" not in parsed["message"]
    assert "sk-bridge-secret12345" not in parsed["message"]
    assert "[REDACTED]" in parsed["message"]


def test_uvicorn_loggers_have_json_formatter_and_redact_filter(tmp_path: Path) -> None:
    _make_test_app(tmp_path)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uv_logger = logging.getLogger(name)
        assert uv_logger.handlers
        assert any(isinstance(h.formatter, JsonLogFormatter) for h in uv_logger.handlers)
        assert any(
            any(isinstance(f, _SecretRedactFilter) for f in h.filters)
            for h in uv_logger.handlers
        )
