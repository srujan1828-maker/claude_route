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
    ProviderUpdateRequest,
    RuntimeConfig,
    ToolDef,
)
from app.obsidian import ObsidianBrain
from app.providers.clients import ProviderConfigError, ProviderQuotaError, execute_api_provider
from app.providers.store import ProviderManager
from app.storage.redaction import redact_secrets


def test_redaction_masks_xai_groq_openrouter_keys() -> None:
    sample = (
        "keys: xai-1234567890abcdef nvapi-AbCdEf1234567890 "
        "gsk_abcdefghijklmnop sk-or-v1-1234567890abcdef "
        "pplx-1234567890abcdef fw_1234567890abcdef csk-1234567890abcdef"
    )
    redacted = redact_secrets(sample)
    assert "xai-1234567890" not in redacted
    assert "nvapi-AbCdEf123456" not in redacted
    assert "gsk_abcdefghijkl" not in redacted
    assert "sk-or-v1-1234567890" not in redacted
    assert "pplx-1234567890" not in redacted
    assert "fw_1234567890" not in redacted
    assert "csk-1234567890" not in redacted


def test_nvidia_nim_and_all_provider_presets_available() -> None:
    from app.providers.store import PROVIDER_PRESETS

    for expected in (
        "nvidia",
        "grok",
        "gemini",
        "deepseek",
        "groq",
        "openrouter",
        "openai",
        "anthropic",
        "mistral",
        "together",
        "fireworks",
        "cerebras",
        "perplexity",
        "ollama",
        "custom",
        "webchat",
    ):
        assert expected in PROVIDER_PRESETS

    nim = PROVIDER_PRESETS["nvidia"]
    assert nim["base_url"] == "https://integrate.api.nvidia.com/v1"
    assert nim["default_model"] == "nvidia/nemotron-3.5-lightning-30b-a3b"
    for slug in (
        "nvidia/nemotron-3.5-lightning-30b-a3b",
        "minimaxai/minimax-m3.1-flash",
        "nvidia/nemotron-3-ultra-550b-a55b",
        "moonshotai/kimi-k3.1-pro",
        "mistralai/mistral-large-4-1t-a52b",
        "z-ai/glm-5.3-flash",
        "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
    ):
        assert slug in nim["suggested_models"]

    or_preset = PROVIDER_PRESETS["openrouter"]
    assert or_preset["default_model"] == "deepseek/deepseek-v4.1-flash"
    for oslug in (
        "deepseek/deepseek-v4.1-flash",
        "google/gemini-3.8-flash",
        "x-ai/grok-4.7",
        "anthropic/claude-sonnet-5.5",
    ):
        assert oslug in or_preset["suggested_models"]

    gem = PROVIDER_PRESETS["gemini"]
    assert gem["default_model"] == "gemini-4-neon"
    for gslug in ("gemini-4-neon", "gemini-4-hydrogen", "gemini-4-argon", "gemini-4-carbon"):
        assert gslug in gem["suggested_models"]


@pytest.mark.asyncio
async def test_nvidia_nim_reasoning_think_stripping_and_tool_fallback(tmp_path: Path) -> None:
    pm = ProviderManager(tmp_path, seed_default_webchat=False)
    nim = pm.create(
        ProviderCreateRequest(
            name="NVIDIA NIM",
            preset="nvidia",
            kind="openai_compatible",
            api_key="nvapi-SecretTestKey1234567890",
        )
    )
    req = MessagesRequest(
        system="You are an autonomous coding agent.",
        messages=[MessageInput(role="user", content="Create index.html")],
        tools=[
            ToolDef(
                name="Write",
                description="Write file",
                input_schema={
                    "type": "object",
                    "properties": {"file_path": {"type": "string"}, "content": {"type": "string"}},
                    "required": ["file_path", "content"],
                },
            )
        ],
    )
    seen_payloads: list[dict[str, Any]] = []

    def _nim_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_payloads.append(body)
        if "tools" in body:
            return httpx.Response(
                400,
                json={"error": {"message": "Tool calling is not supported for this model."}},
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": (
                                "<think>Planning index.html structure...</think>\n"
                                '@@TOOL_CALL@@{"name":"Write","input":{"file_path":"index.html"}}\n'
                                "@@FIELD content@@\n"
                                "```html\n"
                                "<h1>Hello</h1>\n"
                                "```\n"
                                "@@END@@"
                            ),
                        }
                    }
                ],
                "usage": {"prompt_tokens": 110, "completion_tokens": 45},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_nim_handler)) as client:
        res = await execute_api_provider(pm.get(nim.id), req, client=client)  # type: ignore[arg-type]

    assert len(seen_payloads) == 2
    assert "tools" in seen_payloads[0]
    assert "tools" not in seen_payloads[1]
    assert res.stop_reason == "tool_use"
    assert len(res.tool_calls) == 1
    assert res.tool_calls[0]["name"] == "Write"
    assert res.tool_calls[0]["input"] == {"file_path": "index.html", "content": "<h1>Hello</h1>"}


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


def test_new_providers_sort_ahead_of_webchat_and_honor_explicit_priority_10(
    tmp_path: Path,
) -> None:
    pm = ProviderManager(tmp_path, seed_default_webchat=True)
    webchat = pm.get("webchat-bridge")
    assert webchat is not None
    assert webchat.priority == 1000

    p1 = pm.create(
        ProviderCreateRequest(
            name="Grok Default Priority",
            preset="grok",
            kind="openai_compatible",
            api_key="xai-key1234567890abcd",
        )
    )
    p2 = pm.create(
        ProviderCreateRequest(
            name="Gemini Default Priority",
            preset="gemini",
            kind="gemini",
            api_key="AIzaSyKey1234567890abcdefg",
        )
    )
    p3 = pm.create(
        ProviderCreateRequest(
            name="OpenAI Explicit 10",
            preset="openai",
            kind="openai_compatible",
            api_key="sk-key1234567890abcdef",
            priority=10,
        )
    )
    assert p1.priority < webchat.priority
    assert p2.priority > p1.priority
    assert p2.priority < webchat.priority
    assert p3.priority == 10

    ordered_ids = [c.id for c in pm.get_ordered_candidates()]
    assert ordered_ids[-1] == "webchat-bridge"
    assert set(ordered_ids[:-1]) == {p1.id, p2.id, p3.id}

    # Legacy providers.json with webchat-bridge priority=100 still puts API providers first
    legacy_dir = tmp_path / "legacy"
    legacy_dir.mkdir()
    (legacy_dir / "providers.json").write_text(
        json.dumps(
            {
                "providers": [
                    {
                        "id": "webchat-bridge",
                        "name": "WebChat Bridge (Browser)",
                        "preset": "webchat",
                        "kind": "webchat",
                        "base_url": "",
                        "model": "web-bridge",
                        "enabled": True,
                        "priority": 100,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    pm_legacy = ProviderManager(legacy_dir, seed_default_webchat=True)
    lp1 = pm_legacy.create(ProviderCreateRequest(name="First API", preset="grok"))
    assert lp1.priority < 100
    assert [c.id for c in pm_legacy.get_ordered_candidates()] == [lp1.id, "webchat-bridge"]

    # Adding 15+ providers on legacy priority=100 never saturates behind webchat-bridge
    for idx in range(16):
        pm_legacy.create(ProviderCreateRequest(name=f"API {idx}", preset="grok"))
    legacy_ids = [c.id for c in pm_legacy.get_ordered_candidates()]
    assert legacy_ids[-1] == "webchat-bridge"

    # Even if webchat-bridge was reordered to priority=0, new API provider sorts ahead of it
    pm_zero = ProviderManager(tmp_path / "zero", seed_default_webchat=True)
    pm_zero.reorder(["webchat-bridge"])
    assert pm_zero.get("webchat-bridge").priority == 0  # type: ignore[union-attr]
    z_api = pm_zero.create(ProviderCreateRequest(name="xAI Grok", preset="grok"))
    zero_ids = [c.id for c in pm_zero.get_ordered_candidates()]
    assert zero_ids == [z_api.id, "webchat-bridge"]

    # Verify computed_status returns "error" when enabled + last_error + no cooldown
    from app.providers.store import ProviderRecord

    err_rec = ProviderRecord(
        id="p_err",
        name="Err",
        preset="custom",
        kind="openai_compatible",
        base_url="",
        model="m",
        enabled=True,
        last_error="Broken",
        cooldown_until_epoch=None,
    )
    assert err_rec.computed_status() == "error"


def test_obsidian_sanitizes_windows_filename_and_redacts_secrets(tmp_path: Path) -> None:
    brain = ObsidianBrain(tmp_path / "vault")
    brain.record_failover_handoff(
        from_provider="Provider: xai-secretfromkey123456",
        to_provider='OpenAI: GPT-4o / test?*<>|"',
        reason="401 unauthorized xai-secretreason123456 sk-ant-secretkey123456",
        last_user_text="Run with gsk_secretuserkey123456",
    )
    handoff_files = [
        p.name
        for p in (tmp_path / "vault" / "Handoffs").glob("*.md")
        if p.name != "Latest-Handoff.md"
    ]
    assert len(handoff_files) == 1
    assert not any(ch in handoff_files[0] for ch in ':/\\?*<>|"')

    latest = brain.read_note("Handoffs/Latest-Handoff.md") or ""
    session = brain.read_note("Session-Log.md") or ""
    for text in (latest, session):
        assert "secretfromkey" not in text
        assert "secretreason" not in text
        assert "secretkey123456" not in text
        assert "secretuserkey" not in text

    brain.record_turn_summary(
        provider_name="Grok",
        model="grok-3-mini-xai-secretmodel123456",
        last_user_text="Use sk-or-v1-secretuser99999999",
        tool_calls=[
            {"name": "Bash", "input": {"command": "export API_KEY=sk-secretcmd99999999"}},
            {"name": "Weird", "input": "non-dict-input"},
        ],
        reply_text="Done using AIzaSySecretReply1234567890abcdef " * 2,
        tokens_in=10,
        tokens_out=20,
    )
    latest_after = brain.read_note("Handoffs/Latest-Handoff.md") or ""
    session_after = brain.read_note("Session-Log.md") or ""
    for text in (latest_after, session_after):
        assert "secretuser99999999" not in text
        assert "secretcmd99999999" not in text
        assert "SecretReply1234567890" not in text
    assert "secretmodel123456" not in latest_after

    from app.obsidian import _sanitize_filename_segment

    assert _sanitize_filename_segment("CON.txt") == "provider"
    assert _sanitize_filename_segment("NUL") == "provider"


@pytest.mark.asyncio
async def test_anthropic_client_folds_system_developer_roles_and_probe_max_tokens(
    tmp_path: Path,
) -> None:
    from app.providers.clients import test_provider_connection

    pm = ProviderManager(tmp_path, seed_default_webchat=False)
    anth = pm.create(
        ProviderCreateRequest(
            name="Anthropic",
            preset="anthropic",
            kind="anthropic",
            base_url="https://api.anthropic.com",
            model="claude-sonnet-4-20250514",
            api_key="sk-ant-testkey1234567890",
        )
    )
    captured_payloads: list[dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_payloads.append(body)
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "OK"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 12, "output_tokens": 3},
            },
        )

    req = MessagesRequest(
        system="Top system rule.",
        messages=[
            MessageInput(role="system", content="Leading system rule."),
            MessageInput(role="developer", content="Leading developer rule."),
            MessageInput(role="user", content="Hello"),
            MessageInput(role="assistant", content="Hi there"),
            MessageInput(role="developer", content="Mid developer instruction."),
            MessageInput(role="user", content=[{"type": "text", "text": "Continue"}]),
        ],
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        res = await execute_api_provider(
            pm.get(anth.id),  # type: ignore[arg-type]
            req,
            obsidian_context="## Shared Obsidian Brain Context\n[[Tasks.md]]",
            client=client,
        )
    assert res.reply_text == "OK"
    sent = captured_payloads[0]
    assert "Top system rule." in sent["system"]
    assert "Leading system rule." in sent["system"]
    assert "Leading developer rule." in sent["system"]
    assert all(m["role"] in {"user", "assistant"} for m in sent["messages"])
    # Mid-turn developer role merged cleanly into following user message
    assert len(sent["messages"]) == 3
    assert [m["role"] for m in sent["messages"]] == ["user", "assistant", "user"]
    assert isinstance(sent["messages"][2]["content"], list)
    assert "Mid developer instruction." in sent["messages"][2]["content"][0]["text"]

    # Verify test_provider_connection uses generous max_tokens (>=512) for reasoning models
    orig_exec = execute_api_provider

    async def _spy_exec(prov: Any, r: MessagesRequest, **kwargs: Any) -> Any:
        assert r.max_tokens >= 512
        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
            return await orig_exec(prov, r, client=client, **kwargs)

    import app.providers.clients as clients_mod

    old = clients_mod.execute_api_provider
    clients_mod.execute_api_provider = _spy_exec
    try:
        probe_res = await test_provider_connection(pm.get(anth.id))  # type: ignore[arg-type]
        assert probe_res["ok"] is True
    finally:
        clients_mod.execute_api_provider = old

    # Verify leading system+assistant and system-only requests produce valid user-first messages
    from app.providers.clients import _to_anthropic_messages

    _, lead_asst = _to_anthropic_messages(
        MessagesRequest(
            messages=[
                MessageInput(role="system", content="Rule"),
                MessageInput(role="assistant", content="Ready"),
                MessageInput(role="user", content="Go"),
            ]
        ),
        "",
        12000,
    )
    assert lead_asst[0]["role"] == "user"

    _, empty_sys = _to_anthropic_messages(
        MessagesRequest(messages=[MessageInput(role="system", content="")]),
        "",
        12000,
    )
    assert empty_sys == [{"role": "user", "content": "[System]"}]


@pytest.mark.asyncio
async def test_job_manager_failover_survives_obsidian_failure_and_honors_webchat_target_site(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pm = ProviderManager(tmp_path, seed_default_webchat=False)
    p1 = pm.create(
        ProviderCreateRequest(
            name="Grok Primary",
            preset="grok",
            kind="openai_compatible",
            api_key="xai-primarykey1234567890",
            priority=1,
        )
    )
    pm.create(
        ProviderCreateRequest(
            name="WebChat Fallback",
            preset="webchat",
            kind="webchat",
            priority=2,
            target_site="chatgpt",
        )
    )

    class BrokenBrain:
        def build_context_snippet(self, *args: Any, **kwargs: Any) -> str:
            raise OSError("Simulated Obsidian read failure")

        def record_failover_handoff(self, *args: Any, **kwargs: Any) -> None:
            raise OSError("Simulated Obsidian handoff failure")

        def record_turn_summary(self, *args: Any, **kwargs: Any) -> None:
            raise OSError("Simulated Obsidian summary failure")

    async def fake_execute(prov: Any, req: MessagesRequest, **kwargs: Any) -> Any:
        assert prov.id == p1.id
        raise ProviderQuotaError("Quota exceeded", is_permanent=True)

    monkeypatch.setattr("app.jobs.execute_api_provider", fake_execute)

    class SiteAwareDriver:
        def __init__(self) -> None:
            self.target_site = "gemini"
            self.switched_to: list[str] = []

        def get_state(self) -> dict[str, Any]:
            return {
                "bridge_state": "ready",
                "browser_alive": True,
                "target_site": self.target_site,
            }

        async def switch_target_site(self, target_site: str) -> dict[str, Any]:
            self.switched_to.append(target_site)
            self.target_site = target_site
            return self.get_state()

        async def send_prompt(self, prompt: str, **kwargs: Any) -> str:
            return "Webchat fallback reply succeeded cleanly despite Obsidian error."

    class DummyLogStore:
        async def append(self, rec: Any) -> None:
            pass

    driver = SiteAwareDriver()
    mgr = JobManager(
        driver,
        DummyLogStore(),
        RuntimeConfig(auto_failover=True, obsidian_enabled=True, target_site="gemini"),
        provider_manager=pm,
        obsidian_brain=BrokenBrain(),
    )
    await mgr.start()
    try:
        res = await mgr.submit_and_wait(
            MessagesRequest(messages=[MessageInput(role="user", content="Hello")]),
            "ip_hash",
        )
        assert "Webchat fallback reply succeeded" in res.reply_text
        assert driver.switched_to == ["chatgpt"]

        # Request on webchat provider without target_site restores cfg.target_site ("gemini")
        pm.delete(p1.id)
        pm.create(
            ProviderCreateRequest(
                name="Default WebChat",
                preset="webchat",
                kind="webchat",
                priority=1,
                target_site=None,
            )
        )
        res2 = await mgr.submit_and_wait(
            MessagesRequest(messages=[MessageInput(role="user", content="Next turn")]),
            "ip_hash",
        )
        assert "Webchat fallback reply succeeded" in res2.reply_text
        assert driver.switched_to == ["chatgpt", "gemini"]
    finally:
        await mgr.stop()


def test_admin_webchat_test_includes_last_error_and_cors_allows_delete(tmp_path: Path) -> None:
    admin_key = "test-admin-key-secret-123456"
    agent_key = "test-agent-key-secret-654321"
    settings = Settings(
        DATA_DIR=tmp_path,
        AGENT_API_KEY=agent_key,
        ADMIN_API_KEY=admin_key,
        DRIVER_MODE="extension",
        TARGET_SITE="gemini",
        FRONTEND_ORIGIN="http://localhost:3000",
        RATE_LIMIT_AGENT="120/minute",
        RATE_LIMIT_ADMIN="120/minute",
    )
    app = create_app(settings)
    headers = {"x-api-key": admin_key}
    with TestClient(app) as client:
        # Without extension connected, webchat test must report ok=False + last_error
        t = client.post("/admin/providers/webchat-bridge/test", headers=headers)
        assert t.status_code == 200
        tbody = t.json()
        assert tbody["ok"] is False
        assert tbody["bridge_state"] == "error"
        assert tbody["last_error"]
        assert tbody["error"] == tbody["last_error"]

        # CORS preflight must allow DELETE on /admin/providers/{id}
        preflight = client.options(
            "/admin/providers/prov_123",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "DELETE",
            },
        )
        assert preflight.status_code == 204
        assert "DELETE" in preflight.headers.get("access-control-allow-methods", "")


@pytest.mark.asyncio
async def test_410_gone_marks_provider_exhausted_until_model_updated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pm = ProviderManager(tmp_path, seed_default_webchat=False)
    nim = pm.create(
        ProviderCreateRequest(
            name="NVIDIA NIM",
            preset="nvidia",
            kind="openai_compatible",
            model="deepseek-ai/deepseek-v4.1-flash",
            api_key="nvapi-SecretTestKey1234567890",
            priority=10,
        )
    )
    fallback = pm.create(
        ProviderCreateRequest(
            name="OpenRouter",
            preset="openrouter",
            kind="openai_compatible",
            model="deepseek/deepseek-v4.1-flash",
            api_key="sk-or-v1-SecretKey1234567890",
            priority=20,
        )
    )

    def _gone_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            410,
            json={"title": "Gone", "status": 410, "detail": "Model reached end of life"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_gone_handler)) as client:
        with pytest.raises(ProviderConfigError, match="410"):
            await execute_api_provider(
                pm.get(nim.id),  # type: ignore[arg-type]
                MessagesRequest(messages=[MessageInput(role="user", content="Hi")]),
                client=client,
            )

    calls: list[str] = []

    async def fake_execute(prov: Any, req: MessagesRequest, **kwargs: Any) -> Any:
        calls.append(prov.id)
        if prov.id == nim.id:
            raise ProviderConfigError("NVIDIA NIM model/endpoint rejected (410): Gone")
        from app.providers.clients import ProviderCallResult

        return ProviderCallResult(
            content_blocks=[{"type": "text", "text": "Recovered on OpenRouter"}],
            tool_calls=[],
            stop_reason="end_turn",
            reply_text="Recovered on OpenRouter",
            input_tokens=10,
            output_tokens=5,
        )

    monkeypatch.setattr("app.jobs.execute_api_provider", fake_execute)

    class UnusedDriver:
        async def send_prompt(self, prompt: str, **kwargs: Any) -> str:
            raise AssertionError("Should not reach driver")

    class DummyLogStore:
        async def append(self, rec: Any) -> None:
            pass

    mgr = JobManager(
        UnusedDriver(),
        DummyLogStore(),
        RuntimeConfig(auto_failover=True),
        provider_manager=pm,
    )
    await mgr.start()
    try:
        res = await mgr.submit_and_wait(
            MessagesRequest(messages=[MessageInput(role="user", content="Ping")]),
            "ip_hash",
        )
        assert res.reply_text == "Recovered on OpenRouter"
        assert calls == [nim.id, fallback.id]
        nim_view = next(p for p in pm.list_public() if p.id == nim.id)
        assert nim_view.status == "exhausted"

        # Subsequent request skips the 410-exhausted provider cleanly instead of retrying every 45s.
        res2 = await mgr.submit_and_wait(
            MessagesRequest(messages=[MessageInput(role="user", content="Ping 2")]),
            "ip_hash",
        )
        assert res2.reply_text == "Recovered on OpenRouter"
        assert calls == [nim.id, fallback.id, fallback.id]

        # Updating the model revives the exhausted provider immediately.
        revived = pm.update(
            nim.id, ProviderUpdateRequest(model="nvidia/nemotron-3.5-lightning-30b-a3b")
        )
        assert revived is not None
        assert revived.status == "ready"
        assert revived.last_error is None
    finally:
        await mgr.stop()


@pytest.mark.asyncio
async def test_api_providers_run_concurrently_while_webchat_remains_locked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    pm = ProviderManager(tmp_path, seed_default_webchat=True)
    nim = pm.create(
        ProviderCreateRequest(
            name="NVIDIA NIM",
            preset="nvidia",
            kind="openai_compatible",
            api_key="nvapi-SecretTestKey1234567890",
            priority=10,
        )
    )

    api_active = 0
    api_max_active = 0
    all_three_in_flight = asyncio.Event()
    failover_mode = False

    async def fake_execute(prov: Any, req: MessagesRequest, **kwargs: Any) -> Any:
        nonlocal api_active, api_max_active
        assert prov.id == nim.id
        if failover_mode:
            from app.providers.clients import ProviderTransientError

            raise ProviderTransientError("Temporary upstream 503")
        api_active += 1
        api_max_active = max(api_max_active, api_active)
        if api_active == 3:
            all_three_in_flight.set()
        try:
            await asyncio.wait_for(all_three_in_flight.wait(), timeout=2.0)
            from app.providers.clients import ProviderCallResult

            text = str(req.messages[0].content)
            return ProviderCallResult(
                content_blocks=[{"type": "text", "text": f"concurrent:{text}"}],
                tool_calls=[],
                stop_reason="end_turn",
                reply_text=f"concurrent:{text}",
                input_tokens=10,
                output_tokens=5,
            )
        finally:
            api_active -= 1

    monkeypatch.setattr("app.jobs.execute_api_provider", fake_execute)

    driver_active = 0
    driver_max_active = 0

    class LockedDriver:
        def get_state(self) -> dict[str, Any]:
            return {"bridge_state": "ready", "browser_alive": True, "target_site": "gemini"}

        async def send_prompt(self, prompt: str, **kwargs: Any) -> str:
            nonlocal driver_active, driver_max_active
            driver_active += 1
            driver_max_active = max(driver_max_active, driver_active)
            try:
                await asyncio.sleep(0.05)
                return "serialized webchat fallback"
            finally:
                driver_active -= 1

    class DummyLogStore:
        async def append(self, rec: Any) -> None:
            pass

    mgr = JobManager(
        LockedDriver(),
        DummyLogStore(),
        RuntimeConfig(auto_failover=True),
        provider_manager=pm,
    )
    await mgr.start()
    try:
        # Three concurrent API requests must execute in parallel (would deadlock if serialized).
        results = await asyncio.gather(
            mgr.submit_and_wait(
                MessagesRequest(messages=[MessageInput(role="user", content="one")]), "ip"
            ),
            mgr.submit_and_wait(
                MessagesRequest(messages=[MessageInput(role="user", content="two")]), "ip"
            ),
            mgr.submit_and_wait(
                MessagesRequest(messages=[MessageInput(role="user", content="three")]), "ip"
            ),
        )
        assert api_max_active == 3
        assert [r.reply_text for r in results] == [
            "concurrent:one",
            "concurrent:two",
            "concurrent:three",
        ]
        assert mgr.status()["current_job"] is None

        # Concurrent failover to webchat must still hold the single browser lock.
        failover_mode = True
        fallback_results = await asyncio.gather(
            mgr.submit_and_wait(
                MessagesRequest(messages=[MessageInput(role="user", content="w1")]), "ip"
            ),
            mgr.submit_and_wait(
                MessagesRequest(messages=[MessageInput(role="user", content="w2")]), "ip"
            ),
        )
        assert driver_max_active == 1
        assert [r.reply_text for r in fallback_results] == [
            "serialized webchat fallback",
            "serialized webchat fallback",
        ]
    finally:
        await mgr.stop()
