"""Tests for the Chrome Extension WebSocket connector and ExtensionBridgeDriver."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import socket
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
import websockets
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.config import Settings
from app.main import create_app

AGENT_KEY = "ext-agent-secret-key-123456"
ADMIN_KEY = "ext-admin-secret-key-654321"
EXT_KEY = "ext-only-secret-key-abcdef"


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    return port


def _make_ext_app(tmp_path: Path, *, driver_mode: str = "extension", ext_key: str = ""):
    settings = Settings(
        DATA_DIR=tmp_path,
        AGENT_API_KEY=AGENT_KEY,
        ADMIN_API_KEY=ADMIN_KEY,
        EXTENSION_KEY=ext_key,
        DRIVER_MODE=driver_mode,
        TARGET_SITE="gemini",
        MOCK_MODE=False,
        RATE_LIMIT_AGENT="120/minute",
        RATE_LIMIT_ADMIN="120/minute",
    )
    return create_app(settings)


def test_extension_ws_auth_and_mode_guards(tmp_path: Path) -> None:
    app_pw = _make_ext_app(tmp_path / "pw", driver_mode="playwright")
    with TestClient(app_pw) as client:
        with (
            pytest.raises(WebSocketDisconnect) as exc_info,
            client.websocket_connect(f"/extension/ws?token={ADMIN_KEY}"),
        ):
            pass
        assert exc_info.value.code == 4409

    app_ext = _make_ext_app(tmp_path / "ext", driver_mode="extension", ext_key=EXT_KEY)
    with TestClient(app_ext) as client:
        with (
            pytest.raises(WebSocketDisconnect) as exc_bad,
            client.websocket_connect("/extension/ws?token=wrong-token"),
        ):
            pass
        assert exc_bad.value.code == 4401

        with client.websocket_connect(f"/extension/ws?token={EXT_KEY}") as ws:
            welcome = ws.receive_json()
            assert welcome["type"] == "welcome"
            assert welcome["target_site"] == "gemini"
            assert "gemini.google.com" in welcome["site_config"]["url"]


@pytest.mark.asyncio
async def test_extension_end_to_end_messages_health_screenshot_and_switch(
    tmp_path: Path,
) -> None:
    app = _make_ext_app(tmp_path, driver_mode="extension")
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    serve_task = asyncio.create_task(server.serve())

    try:
        while not server.started:
            await asyncio.sleep(0.02)

        base_http = f"http://127.0.0.1:{port}"
        ws_url = f"ws://127.0.0.1:{port}/extension/ws?token={ADMIN_KEY}"

        async with httpx.AsyncClient(base_url=base_http, timeout=10.0) as http:
            # Before extension connects: /readyz must be 503
            rz_before = await http.get("/readyz")
            assert rz_before.status_code == 503
            assert rz_before.json()["browser_alive"] is False

            received_commands: list[dict[str, Any]] = []
            simulate_logged_out = False

            async def _extension_loop(ws: Any) -> None:
                while True:
                    raw = await ws.recv()
                    msg = json.loads(raw)
                    received_commands.append(msg)
                    mtype = msg.get("type")
                    if mtype == "welcome":
                        await ws.send(
                            json.dumps(
                                {
                                    "type": "hello",
                                    "bridge_state": "ready",
                                    "current_url": "https://gemini.google.com/app",
                                }
                            )
                        )
                    elif mtype == "run_prompt":
                        if simulate_logged_out:
                            await ws.send(
                                json.dumps(
                                    {
                                        "type": "prompt_error",
                                        "job_id": msg["job_id"],
                                        "bridge_state": "logged_out",
                                        "selector": "logged_out_indicator",
                                        "error": "Session logged out",
                                    }
                                )
                            )
                        elif "Please read README" in msg["prompt"]:
                            await ws.send(
                                json.dumps(
                                    {
                                        "type": "prompt_result",
                                        "job_id": msg["job_id"],
                                        "text": (
                                            '@@TOOL_CALL@@{"name":"read_file",'
                                            '"input":{"path":"README.md"}}@@END@@'
                                        ),
                                        "current_url": "https://gemini.google.com/app/chat1",
                                    }
                                )
                            )
                        else:
                            await ws.send(
                                json.dumps(
                                    {
                                        "type": "prompt_result",
                                        "job_id": msg["job_id"],
                                        "text": "Extension reply OK",
                                        "current_url": "https://gemini.google.com/app/chat1",
                                    }
                                )
                            )
                    elif mtype == "check_health":
                        health_state = "logged_out" if simulate_logged_out else "ready"
                        await ws.send(
                            json.dumps(
                                {
                                    "type": "health_result",
                                    "request_id": msg["request_id"],
                                    "bridge_state": health_state,
                                    "current_url": "https://gemini.google.com/app",
                                }
                            )
                        )
                    elif mtype == "screenshot":
                        fake_png = base64.b64encode(b"\x89PNG\r\n\x1a\next-shot").decode("ascii")
                        await ws.send(
                            json.dumps(
                                {
                                    "type": "screenshot_result",
                                    "request_id": msg["request_id"],
                                    "png_base64": f"data:image/png;base64,{fake_png}",
                                }
                            )
                        )

            async with websockets.connect(ws_url) as ws:
                ext_task = asyncio.create_task(_extension_loop(ws))
                try:
                    # Wait for hello to set ready
                    for _ in range(30):
                        rz = await http.get("/readyz")
                        if rz.status_code == 200:
                            break
                        await asyncio.sleep(0.05)
                    assert rz.status_code == 200
                    assert rz.json()["bridge_state"] == "ready"

                    # Non-streaming tool call through extension
                    resp = await http.post(
                        "/v1/messages",
                        headers={"x-api-key": AGENT_KEY},
                        json={
                            "model": "web-bridge",
                            "max_tokens": 256,
                            "tools": [
                                {
                                    "name": "read_file",
                                    "description": "Read a file",
                                    "input_schema": {
                                        "type": "object",
                                        "properties": {"path": {"type": "string"}},
                                        "required": ["path"],
                                    },
                                }
                            ],
                            "messages": [{"role": "user", "content": "Please read README"}],
                        },
                    )
                    assert resp.status_code == 200
                    body = resp.json()
                    assert body["stop_reason"] == "tool_use"
                    assert body["content"][0]["type"] == "tool_use"
                    assert body["content"][0]["name"] == "read_file"

                    # Streaming SSE through extension
                    async with http.stream(
                        "POST",
                        "/v1/messages",
                        headers={"x-api-key": AGENT_KEY},
                        json={
                            "model": "web-bridge",
                            "max_tokens": 64,
                            "stream": True,
                            "messages": [{"role": "user", "content": "Hi"}],
                        },
                    ) as sresp:
                        assert sresp.status_code == 200
                        sse_text = (await sresp.aread()).decode("utf-8")
                        assert "event: message_start" in sse_text
                        assert "Extension reply OK" in sse_text
                        assert "event: message_stop" in sse_text

                    # Screenshot via extension
                    ss = await http.post(
                        "/admin/screenshot",
                        headers={"x-api-key": ADMIN_KEY},
                    )
                    assert ss.status_code == 200
                    assert ss.content.startswith(b"\x89PNG\r\n\x1a\n")

                    # Switch target site via /admin/config
                    cfg = await http.put(
                        "/admin/config",
                        headers={"x-api-key": ADMIN_KEY},
                        json={"target_site": "chatgpt"},
                    )
                    assert cfg.status_code == 200
                    assert cfg.json()["target_site"] == "chatgpt"
                    assert any(c.get("type") == "switch_site" for c in received_commands)

                    # Simulate logged_out -> auto-pause -> resume fails 409 -> recover -> 200
                    simulate_logged_out = True
                    err_resp = await http.post(
                        "/v1/messages",
                        headers={"x-api-key": AGENT_KEY},
                        json={
                            "model": "web-bridge",
                            "max_tokens": 64,
                            "messages": [{"role": "user", "content": "Hello"}],
                        },
                    )
                    assert err_resp.status_code == 503
                    res_409 = await http.post("/admin/resume", headers={"x-api-key": ADMIN_KEY})
                    assert res_409.status_code == 409

                    simulate_logged_out = False
                    res_200 = await http.post("/admin/resume", headers={"x-api-key": ADMIN_KEY})
                    assert res_200.status_code == 200
                    assert res_200.json()["bridge_state"] == "ready"
                finally:
                    ext_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await ext_task

            # After WS closes: /readyz returns 503
            for _ in range(20):
                rz_after = await http.get("/readyz")
                if rz_after.status_code == 503:
                    break
                await asyncio.sleep(0.05)
            assert rz_after.status_code == 503
            assert rz_after.json()["browser_alive"] is False
    finally:
        server.should_exit = True
        await serve_task
