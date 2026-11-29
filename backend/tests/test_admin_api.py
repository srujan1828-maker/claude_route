"""Tests for /admin/* endpoints, /healthz, /readyz, and SSE /admin/events."""

from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from app.bridge.webchat import BrowserUnavailableError
from app.config import Settings
from app.main import create_app
from app.models import CurrentJobInfo, LogRecord, RequestSummary, StorageSyncStatus


class FakeDriver:
    def __init__(self) -> None:
        self.bridge_state = "ready"
        self.browser_alive = True
        self.last_error: str | None = None
        self.restart_called = 0
        self.target_site = "mock"

    def get_state(self) -> dict[str, Any]:
        return {
            "bridge_state": self.bridge_state,
            "browser_alive": self.browser_alive,
            "last_error": self.last_error,
            "target_site": self.target_site,
            "current_url": "http://127.0.0.1:8099",
        }

    def list_available_sites(self) -> list[str]:
        return ["chatgpt", "gemini", "mock"]

    async def switch_target_site(self, target_site: str) -> dict[str, Any]:
        self.target_site = target_site
        return self.get_state()

    async def restart(self) -> None:
        self.restart_called += 1
        self.bridge_state = "ready"

    async def screenshot(self) -> bytes:
        return b"\x89PNG\r\n\x1a\nfake-png-bytes"


class FakeJobManager:
    def __init__(self, driver: FakeDriver) -> None:
        self._driver = driver
        self.paused = False
        self.pause_reason: str | None = None
        self.cancelled_ids: list[str] = []
        self.active_ids = {"job_running_1"}
        self.restart_browser_called = 0

    def status(self) -> dict[str, Any]:
        return {
            "queue_length": 1,
            "current_job": CurrentJobInfo(
                id="job_running_1",
                status="running",
                queued_at="2026-01-01T00:00:00Z",
                started_at="2026-01-01T00:00:01Z",
                elapsed_ms=250,
            ),
            "paused": self.paused,
            "last_successful_reply_at": "2026-01-01T00:00:00Z",
        }

    def pause(self, reason: str = "manual") -> None:
        self.paused = True
        self.pause_reason = reason

    async def resume(self) -> tuple[bool, str]:
        state = self._driver.bridge_state
        if state == "ready" and self._driver.browser_alive:
            self.paused = False
            self.pause_reason = None
            return True, state
        self.paused = True
        return False, state

    async def restart_browser(self) -> dict[str, Any]:
        self.restart_browser_called += 1
        await self._driver.restart()
        return self._driver.get_state()

    async def switch_target_site(self, target_site: str) -> dict[str, Any]:
        return await self._driver.switch_target_site(target_site)

    def cancel(self, job_id: str) -> bool:
        self.cancelled_ids.append(job_id)
        return job_id in self.active_ids


class FakeLogStore:
    def __init__(self) -> None:
        self.records = [
            LogRecord(
                id="req_1",
                ts="2026-01-01T00:00:00Z",
                client_ip_hash="abc123",
                model="web-bridge",
                request=RequestSummary(
                    system_chars=10,
                    n_messages=1,
                    n_tools=0,
                    last_user_text="hello world",
                ),
                prompt_chars=40,
                reply_text="hi there",
                tool_calls=[],
                stop_reason="end_turn",
                tokens_est={"input": 10, "output": 2},
                latency_ms=120,
                status="done",
            )
        ]

    def query(
        self,
        limit: int = 50,
        cursor: str | None = None,
        status: str | None = None,
        q: str | None = None,
    ) -> dict[str, Any]:
        items = [r.model_dump() for r in self.records]
        if status:
            items = [r for r in items if r["status"] == status]
        if q:
            items = [r for r in items if q.lower() in r["request"]["last_user_text"].lower()]
        return {"items": items[:limit], "next_cursor": None, "total": len(items)}

    def get(self, record_id: str) -> LogRecord | None:
        for r in self.records:
            if r.id == record_id:
                return r
        return None

    def stats(self) -> dict[str, Any]:
        return {
            "total_requests": 1,
            "success_count": 1,
            "failed_count": 0,
            "cancelled_count": 0,
            "success_rate": 1.0,
            "avg_latency_ms": 120.0,
            "p95_latency_ms": 120.0,
            "total_tokens_est": {"input": 10, "output": 2},
            "hourly": [],
            "daily": [],
            "tool_counts": [],
        }

    def export(self, fmt: str) -> tuple[str, str]:
        if fmt == "md":
            return "# Bridge Logs\n\n- req_1\n", "text/markdown"
        if fmt == "json":
            return json.dumps([r.model_dump() for r in self.records]), "application/json"
        return "\n".join(r.model_dump_json() for r in self.records) + "\n", "application/x-ndjson"


class FakeStorageBackend:
    def __init__(self) -> None:
        self.sync_calls = 0

    def status(self) -> StorageSyncStatus:
        return StorageSyncStatus(
            backend="drive",
            last_sync_at="2026-01-01T00:00:00Z",
            last_sync_status="ok",
            dirty=False,
            file_id="drive-file-123",
            target_url="https://drive.google.com/file/d/drive-file-123/view",
        )

    async def sync_now(self) -> StorageSyncStatus:
        self.sync_calls += 1
        return self.status()

    async def shutdown(self) -> None:
        return None


def _build_admin_test_app(tmp_path: Path):
    settings = Settings(
        DATA_DIR=tmp_path,
        AGENT_API_KEY="agent-key-for-admin-tests-1",
        ADMIN_API_KEY="admin-key-for-admin-tests-2",
        PUBLIC_BASE_URL="https://bridge.example.com",
        MOCK_MODE=True,
        VERSION="0.1.0-test",
    )
    app = create_app(settings)
    driver = FakeDriver()
    app.state.driver = driver
    app.state.job_manager = FakeJobManager(driver)
    app.state.log_store = FakeLogStore()
    app.state.storage_backend = FakeStorageBackend()
    return app


ADMIN_HEADERS = {"x-api-key": "admin-key-for-admin-tests-2"}


def test_healthz_and_readyz(tmp_path: Path) -> None:
    app = _build_admin_test_app(tmp_path)
    with TestClient(app) as client:
        hz = client.get("/healthz")
        assert hz.status_code == 200
        assert hz.json() == {"status": "ok", "version": "0.1.0-test"}

        rz_ok = client.get("/readyz")
        assert rz_ok.status_code == 200
        assert rz_ok.json()["status"] == "ready"

        app.state.job_manager.pause("manual")
        rz_paused = client.get("/readyz")
        assert rz_paused.status_code == 503
        assert rz_paused.json()["paused"] is True

        app.state.job_manager.paused = False
        app.state.driver.browser_alive = False
        rz_dead = client.get("/readyz")
        assert rz_dead.status_code == 503
        assert rz_dead.json()["browser_alive"] is False

        app.state.driver.browser_alive = True
        app.state.driver.bridge_state = "captcha"
        rz_captcha = client.get("/readyz")
        assert rz_captcha.status_code == 503
        assert rz_captcha.json()["bridge_state"] == "captcha"


def test_admin_status_requests_stats_and_export(tmp_path: Path) -> None:
    app = _build_admin_test_app(tmp_path)
    with TestClient(app) as client:
        st = client.get("/admin/status", headers=ADMIN_HEADERS)
        assert st.status_code == 200
        data = st.json()
        assert data["bridge_state"] == "ready"
        assert data["queue_length"] == 1
        assert data["current_job"]["id"] == "job_running_1"
        assert data["drive_sync"]["file_id"] == "drive-file-123"
        assert data["mock_mode"] is True

        reqs = client.get("/admin/requests?status=done&q=hello", headers=ADMIN_HEADERS)
        assert reqs.status_code == 200
        assert reqs.json()["total"] == 1
        assert reqs.json()["items"][0]["id"] == "req_1"

        one = client.get("/admin/requests/req_1", headers=ADMIN_HEADERS)
        assert one.status_code == 200
        assert one.json()["reply_text"] == "hi there"

        missing = client.get("/admin/requests/does_not_exist", headers=ADMIN_HEADERS)
        assert missing.status_code == 404
        assert missing.json()["error"]["type"] == "not_found_error"

        stats = client.get("/admin/stats", headers=ADMIN_HEADERS)
        assert stats.status_code == 200
        assert stats.json()["total_requests"] == 1

        for fmt in ("jsonl", "json", "md"):
            exp = client.get(f"/admin/export?format={fmt}", headers=ADMIN_HEADERS)
            assert exp.status_code == 200
            assert f'filename="bridge_log.{fmt}"' in exp.headers.get("content-disposition", "")


def test_admin_controls_and_config(tmp_path: Path) -> None:
    app = _build_admin_test_app(tmp_path)
    with TestClient(app) as client:
        sync_resp = client.post("/admin/sync", headers=ADMIN_HEADERS)
        assert sync_resp.status_code == 200
        assert sync_resp.json()["ok"] is True
        assert app.state.storage_backend.sync_calls == 1

        pause_resp = client.post("/admin/pause", headers=ADMIN_HEADERS)
        assert pause_resp.status_code == 200
        assert pause_resp.json() == {"paused": True}
        assert app.state.job_manager.pause_reason == "manual"

        # Cannot resume while browser is in captcha/unhealthy state -> 409 Conflict
        app.state.driver.bridge_state = "captcha"
        resume_fail = client.post("/admin/resume", headers=ADMIN_HEADERS)
        assert resume_fail.status_code == 409
        assert resume_fail.json()["paused"] is True
        assert resume_fail.json()["bridge_state"] == "captcha"

        # Resume succeeds once browser is ready -> 200
        app.state.driver.bridge_state = "ready"
        resume_resp = client.post("/admin/resume", headers=ADMIN_HEADERS)
        assert resume_resp.status_code == 200
        assert resume_resp.json()["paused"] is False
        assert resume_resp.json()["bridge_state"] == "ready"

        restart_resp = client.post("/admin/restart-browser", headers=ADMIN_HEADERS)
        assert restart_resp.status_code == 200
        assert restart_resp.json() == {"ok": True, "bridge_state": "ready"}
        assert app.state.job_manager.restart_browser_called == 1
        assert app.state.driver.restart_called == 1

        orig_restart_browser = app.state.job_manager.restart_browser

        async def _failing_restart_browser() -> dict[str, Any]:
            raise BrowserUnavailableError("No space left on device", bridge_state="error")

        app.state.job_manager.restart_browser = _failing_restart_browser
        try:
            restart_fail = client.post("/admin/restart-browser", headers=ADMIN_HEADERS)
            assert restart_fail.status_code == 503
            assert restart_fail.json() == {
                "ok": False,
                "bridge_state": "error",
                "detail": "No space left on device",
            }
        finally:
            app.state.job_manager.restart_browser = orig_restart_browser

        shot_resp = client.post("/admin/screenshot", headers=ADMIN_HEADERS)
        assert shot_resp.status_code == 200
        assert shot_resp.headers["content-type"].startswith("image/png")
        assert shot_resp.content.startswith(b"\x89PNG")

        cancel_ok = client.post("/admin/cancel/job_running_1", headers=ADMIN_HEADERS)
        assert cancel_ok.status_code == 200
        assert cancel_ok.json() == {"cancelled": True, "job_id": "job_running_1"}

        cancel_miss = client.post("/admin/cancel/unknown_job", headers=ADMIN_HEADERS)
        assert cancel_miss.status_code == 200
        assert cancel_miss.json() == {"cancelled": False, "job_id": "unknown_job"}

        cfg_get = client.get("/admin/config", headers=ADMIN_HEADERS)
        assert cfg_get.status_code == 200
        assert cfg_get.json()["conversation_mode"] == "new_chat"

        cfg_put = client.put(
            "/admin/config",
            headers=ADMIN_HEADERS,
            json={"reply_timeout_seconds": 300, "log_full_prompts": True, "target_site": "gemini"},
        )
        assert cfg_put.status_code == 200
        assert cfg_put.json()["reply_timeout_seconds"] == 300
        assert cfg_put.json()["log_full_prompts"] is True
        assert cfg_put.json()["target_site"] == "gemini"
        assert app.state.driver.target_site == "gemini"

        sites_resp = client.get("/admin/sites", headers=ADMIN_HEADERS)
        assert sites_resp.status_code == 200
        assert "gemini" in sites_resp.json()["sites"]
        assert sites_resp.json()["active"] == "gemini"

        bad_site = client.put(
            "/admin/config",
            headers=ADMIN_HEADERS,
            json={"target_site": "nonexistent_site"},
        )
        assert bad_site.status_code == 400
        recent = app.state.event_bus.recent(5)
        assert any(ev.type == "config_updated" for ev in recent)


def test_admin_connection_and_key_rotation(tmp_path: Path) -> None:
    app = _build_admin_test_app(tmp_path)
    with TestClient(app) as client:
        conn = client.get("/admin/connection", headers=ADMIN_HEADERS)
        assert conn.status_code == 200
        conn_data = conn.json()
        assert conn_data["base_url"] == "https://bridge.example.com"
        assert conn_data["model"] == "web-bridge"
        assert "ANTHROPIC_BASE_URL=https://bridge.example.com" in conn_data["env_lines"]
        assert "ANTHROPIC_AUTH_TOKEN=agent-key-for-admin-tests-1" in conn_data["env_lines"]
        assert "ANTHROPIC_MODEL=web-bridge" in conn_data["env_lines"]
        assert "ANTHROPIC_SMALL_FAST_MODEL=web-bridge" in conn_data["env_lines"]
        assert "admin-key-for-admin-tests-2" not in json.dumps(conn_data)

        rot = client.post("/admin/keys/rotate-agent", headers=ADMIN_HEADERS)
        assert rot.status_code == 200
        new_key = rot.json()["agent_api_key"]
        assert new_key.startswith("sk-bridge-")

        # Event emitted without the raw key
        rotated_events = [
            e for e in app.state.event_bus.recent(10) if e.type == "agent_key_rotated"
        ]
        assert len(rotated_events) == 1
        assert new_key not in json.dumps(rotated_events[0].model_dump())

        # Old agent key rejected, new key accepted on /v1/models
        assert (
            client.get(
                "/v1/models",
                headers={"x-api-key": "agent-key-for-admin-tests-1"},
            ).status_code
            == 401
        )
        assert client.get("/v1/models", headers={"x-api-key": new_key}).status_code == 200

        # Connection endpoint reflects new key and still hides admin key
        conn2 = client.get("/admin/connection", headers=ADMIN_HEADERS).json()
        assert f"ANTHROPIC_AUTH_TOKEN={new_key}" in conn2["env_lines"]
        assert "admin-key-for-admin-tests-2" not in json.dumps(conn2)


@pytest.mark.asyncio
async def test_admin_events_sse_replay_and_live(tmp_path: Path) -> None:
    app = _build_admin_test_app(tmp_path)
    app.state.sse_keepalive_seconds = 0.2
    await app.state.event_bus.emit("bridge_ready", {"site": "mock"})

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

        async with (
            httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=5.0) as client,
            client.stream("GET", "/admin/events?replay=true", headers=ADMIN_HEADERS) as resp,
        ):
            assert resp.status_code == 200
            assert resp.headers["content-type"].startswith("text/event-stream")

            lines = resp.aiter_lines()
            received_chunks: list[str] = []

            async def _read_until(target: str) -> None:
                while True:
                    line = await asyncio.wait_for(anext(lines), timeout=3.0)
                    received_chunks.append(line)
                    if target in line:
                        return

            await _read_until("bridge_ready")
            await app.state.event_bus.emit("job_finished", {"job_id": "job_42"})
            await _read_until("job_finished")
            await _read_until(": keepalive")

            joined = "\n".join(received_chunks)
            assert "event: bridge_event" in joined
            assert '"type":"bridge_ready"' in joined
            assert '"job_id":"job_42"' in joined
            assert ": keepalive" in joined
    finally:
        server.should_exit = True
        await serve_task
