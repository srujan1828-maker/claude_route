"""Tests for multi-provider failover chain, API adapters, and Obsidian shared brain."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.testclient import TestClient

from app.config import Settings
from app.jobs import JobManager
from app.main import create_app
from app.models import (
    MessageInput,
    MessagesRequest,
    ProviderCreateRequest,
    RuntimeConfig,
    ToolDef,
)
from app.obsidian import ObsidianBrain
from app.providers.clients import ProviderQuotaError, execute_api_provider
from app.providers.store import ProviderManager
from app.storage.redaction import redact_secrets


def test_redaction_masks_xai_groq_openrouter_keys() -> None:
    sample = "keys: xai-1234567890abcdef gsk_abcdefghijklmnop sk-or-v1-1234567890abcdef"
    redacted = redact_secrets(sample)
    assert "xai-1234567890" not in redacted
    assert "gsk_abcdefghijkl" not in redacted
    assert "sk-or-v1-1234567890" not in redacted


def test_provider_manager_crud_masking_and_token_limit_exhaustion(tmp_path: Path) -> None:
    pm = ProviderManager(tmp_path, seed_default_webchat=True)
    initial = pm.list_public()
    assert len(initial) == 1
    assert initial[0].id == "webchat-bridge"

    grok = pm.create(
        ProviderCreateRequest(
            name="Grok Fast",
            preset="grok",
            kind="openai_compatible",
            base_url="https://api.x.ai/v1",
            model="grok-3-mini",
            api_key="xai-secretkey1234567890",
            priority=1,
            token_limit=500,
        )
    )
    assert grok.has_api_key is True
    assert "secretkey" not in grok.api_key_masked
    assert grok.api_key_masked.startswith("xai-")

    gemini = pm.create(
        ProviderCreateRequest(
            name="Gemini Backup",
            preset="gemini",
            kind="gemini",
            base_url="https://generativelanguage.googleapis.com/v1beta",
            model="gemini-2.5-flash",
            api_key="AIzaSyFakeKeyValue1234567890abcd",
            priority=2,
            token_limit=0,
        )
    )

    ordered = pm.get_ordered_candidates()
    assert [c.id for c in ordered] == [grok.id, gemini.id, "webchat-bridge"]

    # Exceed Grok's 500-token limit -> status shifts to exhausted automatically
    view, became_exhausted = pm.record_usage(grok.id, input_tokens=300, output_tokens=250)
    assert became_exhausted is True
    assert view is not None and view.status == "exhausted"

    remaining = pm.get_ordered_candidates()
    assert [c.id for c in remaining] == [gemini.id, "webchat-bridge"]

    # Reset brings Grok back online
    reset_view = pm.reset(grok.id)
    assert reset_view is not None
    assert reset_view.status == "ready"
    assert reset_view.total_tokens_used == 0


def test_obsidian_brain_vault_context_handoffs_and_traversal_guard(tmp_path: Path) -> None:
    vault = tmp_path / "my_obsidian_vault"
    brain = ObsidianBrain(vault)
    notes = {n["path"] for n in brain.list_notes()}
    assert {
        "00-Index.md",
        "Architecture.md",
        "Decisions.md",
        "Tasks.md",
        "Handoffs/Latest-Handoff.md",
        "Session-Log.md",
    }.issubset(notes)

    brain.write_note("Specs/SnakeGame.md", "# Snake Spec\nUse pygame 60 FPS with neon palette.")
    brain.record_failover_handoff(
        from_provider="Grok Fast",
        to_provider="Gemini Backup",
        reason="Grok token limit reached",
        last_user_text="Build snake game in D:/app",
    )

    ctx = brain.build_context_snippet("Update the snake game palette", max_chars=2500)
    assert "## Shared Obsidian Brain Context" in ctx
    assert "Grok Fast -> Gemini Backup" in ctx
    assert "SnakeGame.md" in ctx

    with pytest.raises(ValueError):
        brain.read_note("../outside.md")
    with pytest.raises(ValueError):
        brain.write_note("../../evil.md", "nope")


@pytest.mark.asyncio
async def test_openai_and_gemini_clients_tool_translation_and_quota_detection(
    tmp_path: Path,
) -> None:
    pm = ProviderManager(tmp_path, seed_default_webchat=False)
    grok = pm.create(
        ProviderCreateRequest(
            name="Grok",
            preset="grok",
            kind="openai_compatible",
            base_url="https://api.x.ai/v1",
            model="grok-3-mini",
            api_key="xai-test1234567890abcdef",
        )
    )
    gemini = pm.create(
        ProviderCreateRequest(
            name="Gemini",
            preset="gemini",
            kind="gemini",
            base_url="https://generativelanguage.googleapis.com/v1beta",
            model="gemini-2.5-flash",
            api_key="AIzaSyFakeTestKey1234567890abcde",
        )
    )

    req = MessagesRequest(
        system="You are an agent.",
        messages=[MessageInput(role="user", content="Create app.py")],
        tools=[
            ToolDef(
                name="Write",
                description="Write file",
                input_schema={
                    "type": "object",
                    "properties": {"file_path": {"type": "string"}, "content": {"type": "string"}},
                    "required": ["file_path", "content"],
                    "additionalProperties": False,
                },
            )
        ],
    )

    # Test Grok native tool call response
    def _grok_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        assert body["model"] == "grok-3-mini"
        assert body["tools"][0]["function"]["name"] == "Write"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "Write",
                                        "arguments": '{"file_path":"app.py","content":"print(1)"}',
                                    },
                                }
                            ],
                        }
                    }
                ],
                "usage": {"prompt_tokens": 120, "completion_tokens": 40},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_grok_handler)) as client:
        res = await execute_api_provider(
            pm.get(grok.id),  # type: ignore[arg-type]
            req,
            obsidian_context="## Shared Obsidian Brain Context\n[[Tasks.md]]",
            client=client,
        )
    assert res.stop_reason == "tool_use"
    assert len(res.tool_calls) == 1
    assert res.tool_calls[0]["input"] == {"file_path": "app.py", "content": "print(1)"}
    assert res.input_tokens == 120
    assert res.output_tokens == 40

    # Test Grok 429 quota error
    def _grok_429(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            json={"error": {"message": "Rate limit exceeded for tokens per day"}},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_grok_429)) as client:
        with pytest.raises(ProviderQuotaError):
            await execute_api_provider(pm.get(grok.id), req, client=client)  # type: ignore[arg-type]

    # Test Gemini native functionCall + sanitized schema (additionalProperties stripped)
    def _gemini_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("x-goog-api-key") == "AIzaSyFakeTestKey1234567890abcde"
        body = json.loads(request.content.decode("utf-8"))
        decl = body["tools"][0]["functionDeclarations"][0]
        assert "additionalProperties" not in decl["parameters"]
        assert "Shared Obsidian Brain Context" in body["systemInstruction"]["parts"][0]["text"]
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "functionCall": {
                                        "name": "Write",
                                        "args": {"file_path": "app.py", "content": "print(2)"},
                                    }
                                }
                            ]
                        }
                    }
                ],
                "usageMetadata": {"promptTokenCount": 90, "candidatesTokenCount": 30},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_gemini_handler)) as client:
        gres = await execute_api_provider(
            pm.get(gemini.id),  # type: ignore[arg-type]
            req,
            obsidian_context="## Shared Obsidian Brain Context\n[[Tasks.md]]",
            client=client,
        )
    assert gres.stop_reason == "tool_use"
    assert gres.tool_calls[0]["input"]["content"] == "print(2)"


@pytest.mark.asyncio
async def test_job_manager_automatic_failover_writes_obsidian_handoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pm = ProviderManager(tmp_path, seed_default_webchat=False)
    p1 = pm.create(
        ProviderCreateRequest(
            name="Grok Primary",
            preset="grok",
            kind="openai_compatible",
            model="grok-3-mini",
            api_key="xai-primarykey1234567890",
            priority=1,
            token_limit=100,
        )
    )
    pm.create(
        ProviderCreateRequest(
            name="Gemini Fallback",
            preset="gemini",
            kind="gemini",
            model="gemini-2.5-flash",
            api_key="AIzaSyFallbackKey1234567890ab",
            priority=2,
            token_limit=0,
        )
    )
    brain = ObsidianBrain(tmp_path / "obsidian")

    seen_contexts: list[tuple[str, str]] = []

    async def fake_execute(prov: Any, req: MessagesRequest, **kwargs: Any) -> Any:
        from app.providers.clients import ProviderCallResult

        seen_contexts.append((prov.name, kwargs.get("obsidian_context", "")))
        if prov.id == p1.id:
            raise ProviderQuotaError(
                "Grok monthly credits exhausted", is_permanent=True, retry_after_s=3600
            )
        return ProviderCallResult(
            content_blocks=[
                {"type": "text", "text": "Continued seamlessly from Obsidian handoff."}
            ],
            tool_calls=[],
            stop_reason="end_turn",
            reply_text="Continued seamlessly from Obsidian handoff.",
            input_tokens=80,
            output_tokens=20,
        )

    monkeypatch.setattr("app.jobs.execute_api_provider", fake_execute)

    class DummyDriver:
        def get_state(self) -> dict[str, Any]:
            return {"bridge_state": "error", "browser_alive": False}

    class DummyLogStore:
        def __init__(self) -> None:
            self.records: list[Any] = []

        async def append(self, rec: Any) -> None:
            self.records.append(rec)

    class DummyEvents:
        def __init__(self) -> None:
            self.events: list[tuple[str, dict[str, Any]]] = []

        async def emit(self, ev: str, data: dict[str, Any]) -> None:
            self.events.append((ev, data))

    logs = DummyLogStore()
    events = DummyEvents()
    mgr = JobManager(
        DummyDriver(),
        logs,
        RuntimeConfig(auto_failover=True, obsidian_enabled=True),
        event_bus=events,
        provider_manager=pm,
        obsidian_brain=brain,
    )
    await mgr.start()
    try:
        res = await mgr.submit_and_wait(
            MessagesRequest(messages=[MessageInput(role="user", content="Continue building site")]),
            "ip_hash",
        )
        assert "Continued seamlessly" in res.reply_text
        assert len(seen_contexts) == 2
        assert seen_contexts[0][0] == "Grok Primary"
        assert seen_contexts[1][0] == "Gemini Fallback"
        # Gemini received the failover handoff injected into its Obsidian context!
        assert "Grok Primary -> Gemini Fallback" in seen_contexts[1][1]

        assert logs.records[-1].provider_name == "Gemini Fallback"
        assert logs.records[-1].failover_from == "Grok Primary"

        assert pm.get(p1.id).exhausted is True  # type: ignore[union-attr]
        assert any(ev == "provider_switched" for ev, _ in events.events)

        handoff_note = brain.read_note("Handoffs/Latest-Handoff.md") or ""
        assert "Gemini Fallback" in handoff_note
        session_log = brain.read_note("Session-Log.md") or ""
        assert "FAILOVER" in session_log
    finally:
        await mgr.stop()


def test_admin_providers_and_obsidian_endpoints(tmp_path: Path) -> None:
    admin_key = "test-admin-key-secret-123456"
    agent_key = "test-agent-key-secret-654321"
    settings = Settings(
        DATA_DIR=tmp_path,
        AGENT_API_KEY=agent_key,
        ADMIN_API_KEY=admin_key,
        DRIVER_MODE="extension",
        TARGET_SITE="gemini",
        RATE_LIMIT_AGENT="120/minute",
        RATE_LIMIT_ADMIN="120/minute",
    )
    app = create_app(settings)
    headers = {"x-api-key": admin_key}
    with TestClient(app) as client:
        # List initial providers + presets
        plist = client.get("/admin/providers", headers=headers)
        assert plist.status_code == 200
        assert "grok" in plist.json()["presets"]
        assert "gemini" in plist.json()["presets"]

        # Create Grok provider and ensure raw key is never returned
        created = client.post(
            "/admin/providers",
            headers=headers,
            json={
                "name": "Grok API",
                "preset": "grok",
                "kind": "openai_compatible",
                "base_url": "https://api.x.ai/v1",
                "model": "grok-3-mini",
                "api_key": "xai-verysecretvalue9999",
                "token_limit": 50000,
            },
        )
        assert created.status_code == 200
        cdata = created.json()
        assert cdata["has_api_key"] is True
        assert "verysecretvalue" not in json.dumps(cdata)
        pid = cdata["id"]

        # Reorder & reset
        ro = client.put(
            "/admin/providers/reorder",
            headers=headers,
            json={"ordered_ids": [pid, "webchat-bridge"]},
        )
        assert ro.status_code == 200
        assert ro.json()["providers"][0]["id"] == pid

        # Obsidian endpoints + path traversal protection
        obs = client.get("/admin/obsidian", headers=headers)
        assert obs.status_code == 200
        assert any(n["path"] == "Tasks.md" for n in obs.json()["notes"])

        w = client.put(
            "/admin/obsidian/note",
            headers=headers,
            json={"path": "Specs/App.md", "content": "# App\nShared notes."},
        )
        assert w.status_code == 200

        r = client.get("/admin/obsidian/note?path=Specs/App.md", headers=headers)
        assert r.status_code == 200
        assert "Shared notes." in r.json()["content"]

        bad = client.get("/admin/obsidian/note?path=../escape.md", headers=headers)
        assert bad.status_code == 400
