"""End-to-end Playwright tests for WebChatDriver against mock_chat_site."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.bridge.prompt_builder import build_prompt
from app.bridge.tool_protocol import parse_reply
from app.bridge.webchat import BrowserUnavailableError, WebChatDriver
from app.models import MessageInput, MessagesRequest, ToolDef
from scripts.mock_chat_site import MockChatServer


class RecordingEventBus:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    async def emit(self, event_type: str, data: dict[str, Any] | None = None) -> None:
        self.events.append((event_type, data or {}))


@pytest.fixture()
def mock_server() -> MockChatServer:
    with MockChatServer(host="127.0.0.1", port=0) as server:
        yield server


@pytest.mark.asyncio
async def test_normal_reply_and_streaming_wait(tmp_path: Path, mock_server: MockChatServer) -> None:
    bus = RecordingEventBus()
    driver = WebChatDriver(
        data_dir=tmp_path,
        headless=True,
        mock_mode=True,
        mock_site_url=mock_server.url,
        event_bus=bus,
    )
    await driver.start()
    try:
        assert driver.get_state()["bridge_state"] == "ready"
        assert driver.get_state()["browser_alive"] is True

        reply = await driver.send_prompt(
            "Hello mock world",
            new_chat=True,
            timeout_s=15,
            stable_s=0.25,
        )
        assert "Mock reply: Hello mock world" in reply

        png = await driver.screenshot()
        assert png.startswith(b"\x89PNG\r\n\x1a\n")
    finally:
        await driver.stop()


@pytest.mark.asyncio
async def test_new_chat_vs_reuse_mode(tmp_path: Path, mock_server: MockChatServer) -> None:
    driver = WebChatDriver(
        data_dir=tmp_path,
        headless=True,
        mock_mode=True,
        mock_site_url=mock_server.url,
    )
    await driver.start()
    try:
        r1 = await driver.send_prompt("MOCK_RESPONSE:First answer", new_chat=True, stable_s=0.2)
        assert r1 == "First answer"

        r2 = await driver.send_prompt("MOCK_RESPONSE:Second answer", new_chat=False, stable_s=0.2)
        assert r2 == "Second answer"
        assert driver._page is not None
        assert await driver._page.locator(".assistant-message").count() == 2

        r3 = await driver.send_prompt("MOCK_RESPONSE:Fresh chat", new_chat=True, stable_s=0.2)
        assert r3 == "Fresh chat"
        assert await driver._page.locator(".assistant-message").count() == 1
    finally:
        await driver.stop()


@pytest.mark.asyncio
async def test_custom_sites_json_override_and_fallback_selectors(
    tmp_path: Path, mock_server: MockChatServer
) -> None:
    custom_sites = {
        "mock": {
            "url": mock_server.url,
            "prompt_input": ["#nonexistent-input", "#prompt-input"],
            "send_button": ["#nonexistent-send", "#send-button"],
            "new_chat_button": ["#new-chat-button"],
            "stop_button": ["#stop-button"],
            "assistant_message": [".missing-msg", ".assistant-message"],
            "logged_out_indicator": ["#logged-out-banner"],
            "captcha_indicator": ["#captcha-challenge"],
            "rate_limit_indicator": ["#rate-limit-banner"],
            "error_indicator": ["#error-banner"],
        }
    }
    (tmp_path / "sites.json").write_text(json.dumps(custom_sites), encoding="utf-8")

    driver = WebChatDriver(
        data_dir=tmp_path,
        headless=True,
        mock_mode=True,
        mock_site_url=mock_server.url,
    )
    await driver.start()
    try:
        reply = await driver.send_prompt("Fallback test", new_chat=True, stable_s=0.2)
        assert "Fallback test" in reply
    finally:
        await driver.stop()


@pytest.mark.asyncio
async def test_selector_failure_saves_debug_screenshot(
    tmp_path: Path, mock_server: MockChatServer
) -> None:
    broken_sites = {
        "mock": {
            "url": mock_server.url,
            "prompt_input": ["#missing-1", "#missing-2"],
            "send_button": ["#send-button"],
            "new_chat_button": ["#new-chat-button"],
            "stop_button": ["#stop-button"],
            "assistant_message": [".assistant-message"],
            "logged_out_indicator": ["#logged-out-banner"],
            "captcha_indicator": ["#captcha-challenge"],
            "rate_limit_indicator": ["#rate-limit-banner"],
            "error_indicator": ["#error-banner"],
        }
    }
    (tmp_path / "sites.json").write_text(json.dumps(broken_sites), encoding="utf-8")

    driver = WebChatDriver(
        data_dir=tmp_path,
        headless=True,
        mock_mode=True,
        mock_site_url=mock_server.url,
    )
    await driver.start()
    try:
        with pytest.raises(BrowserUnavailableError) as exc_info:
            await driver.send_prompt("Should fail", new_chat=True, stable_s=0.2)
        assert exc_info.value.selector == "prompt_input"
        assert "prompt_input" in str(exc_info.value)
        assert "#missing-1" in str(exc_info.value)

        screenshots = list((tmp_path / "debug").glob("fail_*.png"))
        assert len(screenshots) >= 1
        assert screenshots[0].read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    finally:
        await driver.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["logged_out", "captcha", "rate_limited"])
async def test_blocking_state_detection_and_recovery(
    tmp_path: Path, mock_server: MockChatServer, mode: str
) -> None:
    bus = RecordingEventBus()
    driver = WebChatDriver(
        data_dir=tmp_path,
        headless=True,
        mock_mode=True,
        mock_site_url=mock_server.url,
        event_bus=bus,
    )
    await driver.start()
    try:
        async with httpx.AsyncClient() as client:
            res = await client.post(f"{mock_server.url}/mock/set-state", json={"mode": mode})
            assert res.status_code == 200

        # Wait briefly for client polling to reflect banner in DOM
        await asyncio.sleep(0.25)
        health = await driver.check_health()
        assert health == mode

        with pytest.raises(BrowserUnavailableError) as exc_info:
            await driver.send_prompt("Hello", new_chat=False, stable_s=0.2)
        assert exc_info.value.bridge_state == mode
        assert any(
            ev == "state_changed" and data.get("bridge_state") == mode
            for ev, data in bus.events
        )
        assert list((tmp_path / "debug").glob("fail_*.png"))

        async with httpx.AsyncClient() as client:
            await client.post(f"{mock_server.url}/mock/reset")
        await asyncio.sleep(0.25)
        assert await driver.check_health() == "ready"
    finally:
        await driver.stop()


@pytest.mark.asyncio
async def test_cancel_check_aborts_slow_streaming(
    tmp_path: Path, mock_server: MockChatServer
) -> None:
    async with httpx.AsyncClient() as client:
        await client.post(
            f"{mock_server.url}/mock/set-state",
            json={"mode": "slow", "delay_ms": 5000},
        )

    driver = WebChatDriver(
        data_dir=tmp_path,
        headless=True,
        mock_mode=True,
        mock_site_url=mock_server.url,
    )
    await driver.start()
    try:
        started = time.monotonic()

        async def _cancel_soon() -> bool:
            return (time.monotonic() - started) > 0.25

        with pytest.raises(asyncio.CancelledError):
            await driver.send_prompt(
                "Take a long time",
                new_chat=True,
                timeout_s=15,
                stable_s=0.3,
                cancel_check=_cancel_soon,
            )
        elapsed = time.monotonic() - started
        assert elapsed < 2.0
    finally:
        await driver.stop()


@pytest.mark.asyncio
async def test_mock_tool_call_and_followup_turn_end_to_end(
    tmp_path: Path, mock_server: MockChatServer
) -> None:
    driver = WebChatDriver(
        data_dir=tmp_path,
        headless=True,
        mock_mode=True,
        mock_site_url=mock_server.url,
    )
    await driver.start()
    try:
        tools = [
            ToolDef(
                name="read_file",
                description="Read a file",
                input_schema={
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                },
            )
        ]
        req1 = MessagesRequest(
            messages=[MessageInput(role="user", content='Please read "README.md"')],
            tools=tools,
        )
        built1 = build_prompt(req1)
        raw1 = await driver.send_prompt(built1.prompt_text, new_chat=True, stable_s=0.2)
        parsed1 = parse_reply(raw1, tools)
        assert parsed1.stop_reason == "tool_use"
        assert len(parsed1.tool_calls) == 1
        assert parsed1.tool_calls[0]["name"] == "read_file"
        assert parsed1.tool_calls[0]["input"]["path"] == "README.md"

        tool_id = parsed1.tool_calls[0]["id"]
        req2 = MessagesRequest(
            messages=[
                MessageInput(role="user", content='Please read "README.md"'),
                MessageInput(role="assistant", content=[parsed1.tool_calls[0]]),
                MessageInput(
                    role="user",
                    content=[
                        {
                            "type": "tool_result",
                            "tool_use_id": tool_id,
                            "content": "WebChat Bridge README contents",
                        }
                    ],
                ),
            ],
            tools=tools,
        )
        built2 = build_prompt(req2)
        raw2 = await driver.send_prompt(built2.prompt_text, new_chat=False, stable_s=0.2)
        parsed2 = parse_reply(raw2, tools)
        assert parsed2.stop_reason == "end_turn"
        assert "WebChat Bridge README contents" in raw2
    finally:
        await driver.stop()


@pytest.mark.asyncio
async def test_send_button_hidden_until_prompt_inserted(
    tmp_path: Path, mock_server: MockChatServer
) -> None:
    driver = WebChatDriver(
        data_dir=tmp_path,
        headless=True,
        mock_mode=True,
        mock_site_url=mock_server.url,
    )
    await driver.start()
    try:
        assert driver._page is not None
        # Hide send button when prompt input is empty (simulating ChatGPT UI)
        await driver._page.evaluate(
            """() => {
                const inp = document.getElementById('prompt-input');
                const btn = document.getElementById('send-button');
                const sync = () => {
                    btn.style.display = inp.value.trim() ? 'inline-block' : 'none';
                };
                inp.addEventListener('input', sync);
                sync();
            }"""
        )
        reply = await driver.send_prompt(
            "MOCK_RESPONSE:Works after fill",
            new_chat=False,
            stable_s=0.2,
        )
        assert reply == "Works after fill"
    finally:
        await driver.stop()


@pytest.mark.asyncio
async def test_closed_page_detected_dynamically_in_state_and_send_prompt(
    tmp_path: Path, mock_server: MockChatServer
) -> None:
    driver = WebChatDriver(
        data_dir=tmp_path,
        headless=True,
        mock_mode=True,
        mock_site_url=mock_server.url,
    )
    await driver.start()
    try:
        assert driver.get_state()["bridge_state"] == "ready"
        assert driver._page is not None
        await driver._page.close()

        state = driver.get_state()
        assert state["browser_alive"] is False
        assert state["bridge_state"] == "error"

        with pytest.raises(BrowserUnavailableError) as exc_info:
            await driver.send_prompt("hello", new_chat=True, stable_s=0.2)
        assert exc_info.value.bridge_state == "error"
    finally:
        await driver.stop()


@pytest.mark.asyncio
async def test_chatgpt_selectors_ignore_conversation_message_text(
    tmp_path: Path, mock_server: MockChatServer
) -> None:
    driver = WebChatDriver(
        data_dir=tmp_path,
        headless=True,
        mock_mode=False,
        target_site="chatgpt",
    )
    await driver.start()
    try:
        assert driver._page is not None
        await driver._page.set_content(
            """
            <main>
              <div data-message-author-role="user">
                <p>My app says: Something went wrong and Too many requests. Also Log in.</p>
              </div>
              <div data-message-author-role="assistant">
                <div class="markdown">Let us debug Something went wrong!</div>
                <button type="button">Regenerate</button>
              </div>
              <textarea id="prompt-textarea"></textarea>
            </main>
            """
        )
        assert await driver.check_health() == "ready"
    finally:
        await driver.stop()


@pytest.mark.asyncio
async def test_start_mkdir_oserror_raises_browser_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bus = RecordingEventBus()
    driver = WebChatDriver(
        data_dir=tmp_path,
        headless=True,
        mock_mode=True,
        mock_site_url="http://127.0.0.1:8099",
        event_bus=bus,
    )

    def _boom(*args: Any, **kwargs: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "mkdir", _boom)

    with pytest.raises(BrowserUnavailableError) as exc_info:
        await driver.start()
    assert exc_info.value.bridge_state == "error"
    assert driver.get_state()["bridge_state"] == "error"
    assert any(
        ev == "state_changed" and data.get("bridge_state") == "error"
        for ev, data in bus.events
    )


@pytest.mark.asyncio
async def test_gemini_site_config_and_switch_target_site(
    tmp_path: Path, mock_server: MockChatServer
) -> None:
    driver = WebChatDriver(
        data_dir=tmp_path,
        headless=True,
        mock_mode=True,
        mock_site_url=mock_server.url,
    )
    sites = driver.list_available_sites()
    assert "chatgpt" in sites
    assert "gemini" in sites
    assert "mock" in sites

    await driver.start()
    try:
        assert driver._page is not None
        # Simulate Gemini Quill rich-textarea & model-response DOM locally
        custom_sites = {
            "gemini": {
                "url": mock_server.url,
                "prompt_input": ["rich-textarea div.ql-editor[contenteditable='true']"],
                "send_button": ["button.send-button"],
                "new_chat_button": ["a[aria-label='New chat']"],
                "stop_button": ["button[aria-label='Stop response']"],
                "assistant_message": ["model-response message-content .markdown"],
                "logged_out_indicator": ["a[aria-label='Sign in']"],
                "captcha_indicator": ["#captcha-form"],
                "rate_limit_indicator": ["[role='alert']:has-text('Too many requests')"],
                "error_indicator": ["[role='alert']:has-text('Something went wrong')"],
            },
            "mock": driver._site_config,
        }
        (tmp_path / "sites.json").write_text(json.dumps(custom_sites), encoding="utf-8")

        state = await driver.switch_target_site("gemini")
        assert state["target_site"] == "gemini"
        assert driver.target_site == "gemini"

        await driver._page.set_content(
            """
            <main>
              <rich-textarea>
                <div class="ql-editor ql-blank" contenteditable="true" role="textbox"></div>
              </rich-textarea>
              <button class="send-button" type="button">Send</button>
            </main>
            """
        )
        assert await driver.check_health() == "ready"
        prompt_loc = await driver._require_locator("prompt_input", timeout_ms=2000)
        await driver._insert_prompt(prompt_loc, "Hello Gemini")
        assert await prompt_loc.inner_text() == "Hello Gemini"
    finally:
        await driver.stop()
