"""Unit tests for app.api.messages."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from app.api.messages import require_agent_key, router
from app.models import RuntimeConfig


class BridgePausedError(RuntimeError):
    pass


class QueueOverloadedError(RuntimeError):
    pass


class BrowserUnavailableError(RuntimeError):
    pass


class ProviderQuotaError(RuntimeError):
    pass


class ProviderAuthError(RuntimeError):
    pass


class ProviderConfigError(RuntimeError):
    pass


class ProviderTransientError(RuntimeError):
    pass


@dataclass
class FakeJobResult:
    job_id: str
    content_blocks: list[dict[str, Any]]
    stop_reason: str
    tool_calls: list[dict[str, Any]]
    reply_text: str
    tokens_est: dict[str, int]
    latency_ms: int


class FakeRuntimeConfigManager:
    def __init__(self, cfg: RuntimeConfig | None = None) -> None:
        self._cfg = cfg or RuntimeConfig()

    def get(self) -> RuntimeConfig:
        return self._cfg


def _make_test_app(
    job_manager: Any, runtime_config: FakeRuntimeConfigManager | None = None
) -> FastAPI:
    test_app = FastAPI()
    test_app.include_router(router)
    test_app.dependency_overrides[require_agent_key] = lambda: "test-agent-key"
    test_app.state.job_manager = job_manager
    test_app.state.runtime_config = runtime_config or FakeRuntimeConfigManager()
    return test_app


def _parse_sse_events(raw_body: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for frame in raw_body.strip().split("\n\n"):
        if not frame.strip():
            continue
        ev_name = ""
        data_line = ""
        for line in frame.splitlines():
            if line.startswith("event: "):
                ev_name = line[len("event: ") :].strip()
            elif line.startswith("data: "):
                data_line = line[len("data: ") :].strip()
        events.append((ev_name, json.loads(data_line)))
    return events


@pytest.mark.asyncio
async def test_get_models() -> None:
    app = _make_test_app(AsyncMock())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get("/v1/models")
    assert resp.status_code == 200
    data = resp.json()
    assert data["has_more"] is False
    assert data["first_id"] == "web-bridge"
    assert data["last_id"] == "web-bridge"
    assert data["data"][0]["id"] == "web-bridge"
    assert data["data"][0]["type"] == "model"


@pytest.mark.asyncio
async def test_retrieve_model_by_id() -> None:
    app = _make_test_app(AsyncMock())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        ok_resp = await client.get("/v1/models/web-bridge")
        missing_resp = await client.get("/v1/models/nonexistent-model")

    assert ok_resp.status_code == 200
    assert ok_resp.json() == {
        "id": "web-bridge",
        "type": "model",
        "display_name": "WebChat Bridge",
        "created_at": "2025-01-01T00:00:00Z",
    }
    assert missing_resp.status_code == 404
    assert missing_resp.json()["type"] == "error"
    assert missing_resp.json()["error"]["type"] == "not_found_error"


@pytest.mark.asyncio
async def test_empty_messages_rejected() -> None:
    app = _make_test_app(AsyncMock())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        r1 = await client.post("/v1/messages", json={"model": "web-bridge", "messages": []})
        r2 = await client.post(
            "/v1/messages/count_tokens", json={"model": "web-bridge", "messages": []}
        )
    assert r1.status_code == 422
    assert r2.status_code == 422


@pytest.mark.asyncio
async def test_count_tokens() -> None:
    app = _make_test_app(AsyncMock())
    payload = {
        "model": "web-bridge",
        "system": "Be brief.",
        "messages": [{"role": "user", "content": "Hello world " * 40}],
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.post("/v1/messages/count_tokens", json=payload)
    assert resp.status_code == 200
    body = resp.json()
    assert isinstance(body["input_tokens"], int)
    assert body["input_tokens"] > 100


@pytest.mark.asyncio
async def test_post_messages_non_streaming_text_and_tool_use() -> None:
    job_manager = AsyncMock()
    job_manager.submit_and_wait.return_value = FakeJobResult(
        job_id="job_1",
        content_blocks=[
            {"type": "text", "text": "Reading file now."},
            {
                "type": "tool_use",
                "id": "toolu_0123456789abcdef01234567",
                "name": "read_file",
                "input": {"path": "main.py"},
            },
        ],
        stop_reason="tool_use",
        tool_calls=[{"id": "toolu_0123456789abcdef01234567", "name": "read_file"}],
        reply_text="Reading file now.",
        tokens_est={"input": 42, "output": 18},
        latency_ms=120,
    )
    app = _make_test_app(job_manager)
    req_payload = {
        "model": "web-bridge",
        "max_tokens": 1024,
        "messages": [{"role": "user", "content": "Read main.py"}],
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
        "stream": False,
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.post("/v1/messages", json=req_payload)

    assert resp.status_code == 200
    body = resp.json()
    assert body["id"].startswith("msg_")
    assert body["type"] == "message"
    assert body["role"] == "assistant"
    assert body["model"] == "web-bridge"
    assert body["stop_reason"] == "tool_use"
    assert body["stop_sequence"] is None
    assert body["usage"] == {"input_tokens": 42, "output_tokens": 18}
    assert body["content"][0] == {"type": "text", "text": "Reading file now."}
    assert body["content"][1]["type"] == "tool_use"
    assert body["content"][1]["name"] == "read_file"

    assert job_manager.submit_and_wait.await_count == 1
    call_args = job_manager.submit_and_wait.await_args
    assert len(call_args.args[1]) == 16  # 16-char sha256 IP hash
    assert "is_disconnected" in call_args.kwargs


@pytest.mark.asyncio
async def test_post_messages_streaming_text_and_tool_use_sse() -> None:
    long_text = "Here is a detailed explanation before calling the tool. " * 3
    tool_input = {
        "path": "backend/app/api/messages.py",
        "content": "print('hello world')\n" * 5,
    }
    job_manager = AsyncMock()
    job_manager.submit_and_wait.return_value = FakeJobResult(
        job_id="job_2",
        content_blocks=[
            {"type": "text", "text": long_text},
            {
                "type": "tool_use",
                "id": "toolu_aaaaaaaaaaaaaaaaaaaaaaaa",
                "name": "write_file",
                "input": tool_input,
            },
        ],
        stop_reason="tool_use",
        tool_calls=[{"id": "toolu_aaaaaaaaaaaaaaaaaaaaaaaa", "name": "write_file"}],
        reply_text=long_text,
        tokens_est={"input": 55, "output": 99},
        latency_ms=250,
    )
    app = _make_test_app(job_manager)
    req_payload = {
        "model": "web-bridge",
        "max_tokens": 2048,
        "messages": [{"role": "user", "content": "Write the file"}],
        "stream": True,
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.post("/v1/messages", json=req_payload)

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    events = _parse_sse_events(resp.text)
    event_names = [name for name, _ in events]

    assert event_names[0] == "message_start"
    assert event_names[1] == "ping"
    assert event_names[-2] == "message_delta"
    assert event_names[-1] == "message_stop"

    # Reconstruct text block (index 0) and tool_use input JSON (index 1)
    reconstructed_text = "".join(
        data["delta"]["text"]
        for name, data in events
        if name == "content_block_delta" and data["index"] == 0
    )
    assert reconstructed_text == long_text

    reconstructed_json = "".join(
        data["delta"]["partial_json"]
        for name, data in events
        if name == "content_block_delta" and data["index"] == 1
    )
    assert json.loads(reconstructed_json) == tool_input

    start_tool_event = next(
        data
        for name, data in events
        if name == "content_block_start" and data["index"] == 1
    )
    assert start_tool_event["content_block"] == {
        "type": "tool_use",
        "id": "toolu_aaaaaaaaaaaaaaaaaaaaaaaa",
        "name": "write_file",
        "input": {},
    }

    msg_delta = events[-2][1]
    assert msg_delta["delta"]["stop_reason"] == "tool_use"
    assert msg_delta["usage"] == {"output_tokens": 99}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exc", "expected_status", "expected_error_type", "forbidden_substr"),
    [
        (BridgePausedError("Paused for captcha"), 529, "overloaded_error", None),
        (QueueOverloadedError("Queue full"), 529, "overloaded_error", None),
        (BrowserUnavailableError("Selector missing"), 503, "overloaded_error", None),
        (
            ProviderQuotaError("Quota exceeded xai-secretkey1234567890"),
            429,
            "rate_limit_error",
            "xai-secretkey1234567890",
        ),
        (
            ProviderAuthError("Unauthorized sk-ant-secretkey1234567890"),
            502,
            "api_error",
            "sk-ant-secretkey1234567890",
        ),
        (
            ProviderConfigError("Model retired nvapi-secretkey1234567890"),
            502,
            "api_error",
            "nvapi-secretkey1234567890",
        ),
        (
            ProviderTransientError("Upstream 503 gsk_secretkey1234567890"),
            503,
            "overloaded_error",
            "gsk_secretkey1234567890",
        ),
        (TimeoutError("Timed out"), 504, "api_error", None),
        (RuntimeError("secret-db-password-leak"), 500, "api_error", "secret-db-password-leak"),
    ],
)
async def test_post_messages_error_mapping(
    exc: Exception,
    expected_status: int,
    expected_error_type: str,
    forbidden_substr: str | None,
) -> None:
    job_manager = AsyncMock()
    job_manager.submit_and_wait.side_effect = exc
    app = _make_test_app(job_manager)
    req_payload = {
        "model": "web-bridge",
        "max_tokens": 512,
        "messages": [{"role": "user", "content": "hi"}],
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.post("/v1/messages", json=req_payload)

    assert resp.status_code == expected_status
    body = resp.json()
    assert body["type"] == "error"
    assert body["error"]["type"] == expected_error_type
    if forbidden_substr is not None:
        assert forbidden_substr not in resp.text
