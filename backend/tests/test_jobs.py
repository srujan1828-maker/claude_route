"""Unit tests for JobManager queue, serialization, cancellation, pause, and retries."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.bridge.webchat import BrowserUnavailableError
from app.jobs import (
    BridgePausedError,
    JobCancelledError,
    JobManager,
    QueueOverloadedError,
)
from app.models import LogRecord, MessageInput, MessagesRequest, RuntimeConfig, ToolDef


class FakeRuntimeConfigManager:
    def __init__(self, cfg: RuntimeConfig | None = None) -> None:
        self._cfg = cfg or RuntimeConfig(
            reply_timeout_seconds=10,
            reply_stable_seconds=0.2,
            conversation_mode="new_chat",
            log_full_prompts=False,
        )

    def get(self) -> RuntimeConfig:
        return self._cfg


class FakeLogStore:
    def __init__(self) -> None:
        self.records: list[LogRecord] = []

    async def append(self, record: LogRecord) -> None:
        self.records.append(record)


class FakeEventBus:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    async def emit(self, event_type: str, data: dict[str, Any] | None = None) -> None:
        self.events.append((event_type, data or {}))


class FakeDriver:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []
        self.active_count = 0
        self.max_active = 0
        self.bridge_state = "ready"
        self.restarted = 0

    def get_state(self) -> dict[str, Any]:
        return {"bridge_state": self.bridge_state, "browser_alive": True}

    async def check_health(self) -> str:
        return self.bridge_state

    async def restart(self) -> None:
        self.restarted += 1
        self.bridge_state = "ready"

    async def send_prompt(
        self,
        prompt: str,
        new_chat: bool = True,
        timeout_s: int = 180,
        stable_s: float = 1.5,
        cancel_check: Any = None,
    ) -> str:
        self.active_count += 1
        self.max_active = max(self.max_active, self.active_count)
        self.calls.append({"prompt": prompt, "new_chat": new_chat})
        try:
            return await self._handler(len(self.calls), prompt, new_chat, cancel_check)
        finally:
            self.active_count -= 1


def _make_request(text: str = "hello", tools: list[ToolDef] | None = None) -> MessagesRequest:
    return MessagesRequest(
        messages=[MessageInput(role="user", content=text)],
        tools=tools,
    )


@pytest.mark.asyncio
async def test_fifo_order_and_single_browser_lock() -> None:
    order: list[str] = []

    async def handler(idx: int, prompt: str, new_chat: bool, cancel_check: Any) -> str:
        for tag in ("first", "second", "third"):
            if tag in prompt:
                order.append(tag)
                await asyncio.sleep(0.03)
                return f"ok:{tag}"
        return "ok"

    driver = FakeDriver(handler)
    log_store = FakeLogStore()
    bus = FakeEventBus()
    mgr = JobManager(driver, log_store, FakeRuntimeConfigManager(), event_bus=bus, max_queue_size=5)
    await mgr.start()
    try:
        results = await asyncio.gather(
            mgr.submit_and_wait(_make_request("first"), "ip1"),
            mgr.submit_and_wait(_make_request("second"), "ip2"),
            mgr.submit_and_wait(_make_request("third"), "ip3"),
        )
        assert order == ["first", "second", "third"]
        assert driver.max_active == 1
        assert [r.reply_text for r in results] == ["ok:first", "ok:second", "ok:third"]
        assert len(log_store.records) == 3
        assert all(r.full_prompt is None for r in log_store.records)
        assert mgr.status()["last_successful_reply_at"] is not None
    finally:
        await mgr.stop()


@pytest.mark.asyncio
async def test_queue_overflow_raises() -> None:
    gate = asyncio.Event()

    async def handler(idx: int, prompt: str, new_chat: bool, cancel_check: Any) -> str:
        await gate.wait()
        return "done"

    driver = FakeDriver(handler)
    mgr = JobManager(driver, FakeLogStore(), FakeRuntimeConfigManager(), max_queue_size=2)
    await mgr.start()
    try:
        t1 = asyncio.create_task(mgr.submit_and_wait(_make_request("1"), "ip"))
        await asyncio.sleep(0.02)  # t1 is now popped and holding browser lock
        t2 = asyncio.create_task(mgr.submit_and_wait(_make_request("2"), "ip"))
        t3 = asyncio.create_task(mgr.submit_and_wait(_make_request("3"), "ip"))
        await asyncio.sleep(0.02)

        with pytest.raises(QueueOverloadedError):
            await mgr.submit_and_wait(_make_request("4"), "ip")

        gate.set()
        await asyncio.gather(t1, t2, t3)
    finally:
        await mgr.stop()


@pytest.mark.asyncio
async def test_cancel_queued_and_running_job() -> None:
    running_started = asyncio.Event()

    async def handler(idx: int, prompt: str, new_chat: bool, cancel_check: Any) -> str:
        running_started.set()
        for _ in range(50):
            if cancel_check and await cancel_check():
                raise asyncio.CancelledError("cancelled")
            await asyncio.sleep(0.02)
        return "finished"

    driver = FakeDriver(handler)
    log_store = FakeLogStore()
    bus = FakeEventBus()
    mgr = JobManager(driver, log_store, FakeRuntimeConfigManager(), event_bus=bus, max_queue_size=5)
    await mgr.start()
    try:
        t1 = asyncio.create_task(mgr.submit_and_wait(_make_request("job1"), "ip"))
        await running_started.wait()
        t2 = asyncio.create_task(mgr.submit_and_wait(_make_request("job2"), "ip"))
        await asyncio.sleep(0.02)

        queued_ids = [jid for jid in mgr._jobs if jid != mgr.status()["current_job"]["id"]]
        assert len(queued_ids) == 1
        assert mgr.cancel(queued_ids[0]) is True

        running_id = mgr.status()["current_job"]["id"]
        assert mgr.cancel(running_id) is True

        with pytest.raises(JobCancelledError):
            await t2
        with pytest.raises(JobCancelledError):
            await t1

        await asyncio.sleep(0.05)
        assert mgr.cancel("nonexistent") is False
        statuses = [r.status for r in log_store.records]
        assert statuses == ["cancelled", "cancelled"]
        assert sum(1 for ev, _ in bus.events if ev == "job_cancelled") == 2
    finally:
        await mgr.stop()


@pytest.mark.asyncio
async def test_disconnect_cancels_running_job() -> None:
    disconnected = False

    async def is_disconnected() -> bool:
        return disconnected

    async def handler(idx: int, prompt: str, new_chat: bool, cancel_check: Any) -> str:
        for _ in range(50):
            if cancel_check and await cancel_check():
                raise asyncio.CancelledError("disconnected")
            await asyncio.sleep(0.02)
        return "never"

    mgr = JobManager(FakeDriver(handler), FakeLogStore(), FakeRuntimeConfigManager())
    await mgr.start()
    try:
        task = asyncio.create_task(
            mgr.submit_and_wait(_make_request("slow"), "ip", is_disconnected=is_disconnected)
        )
        await asyncio.sleep(0.05)
        disconnected = True
        with pytest.raises(JobCancelledError):
            await task
    finally:
        await mgr.stop()


@pytest.mark.asyncio
async def test_pause_resume_and_auto_pause_on_challenge() -> None:
    fail_mode = False

    async def handler(idx: int, prompt: str, new_chat: bool, cancel_check: Any) -> str:
        if fail_mode:
            raise BrowserUnavailableError("CAPTCHA detected", bridge_state="captcha")
        return "ok"

    driver = FakeDriver(handler)
    bus = FakeEventBus()
    mgr = JobManager(driver, FakeLogStore(), FakeRuntimeConfigManager(), event_bus=bus)
    await mgr.start()
    try:
        mgr.pause("manual")
        assert mgr.status()["paused"] is True
        with pytest.raises(BridgePausedError):
            await mgr.submit_and_wait(_make_request("hi"), "ip")

        # resume() must refuse if driver health is not ready
        driver.bridge_state = "logged_out"
        resumed, state = await mgr.resume()
        assert resumed is False
        assert state == "logged_out"
        assert mgr.status()["paused"] is True

        driver.bridge_state = "ready"
        resumed, state = await mgr.resume()
        assert resumed is True
        assert state == "ready"
        assert mgr.status()["paused"] is False
        res = await mgr.submit_and_wait(_make_request("hi"), "ip")
        assert res.reply_text == "ok"

        fail_mode = True
        with pytest.raises(BrowserUnavailableError):
            await mgr.submit_and_wait(_make_request("trigger captcha"), "ip")

        assert mgr.status()["paused"] is True
        assert mgr.status()["pause_reason"] == "captcha"
        with pytest.raises(BridgePausedError):
            await mgr.submit_and_wait(_make_request("blocked"), "ip")
    finally:
        await mgr.stop()


@pytest.mark.asyncio
async def test_tool_validation_retry_once_and_success() -> None:
    tools = [
        ToolDef(
            name="echo",
            description="Echo text",
            input_schema={
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
        )
    ]

    async def handler(idx: int, prompt: str, new_chat: bool, cancel_check: Any) -> str:
        if idx == 1:
            return '@@TOOL_CALL@@{"name": "wrong_tool", "input": {}}@@END@@'
        return '@@TOOL_CALL@@{"name": "echo", "input": {"text": "fixed"}}@@END@@'

    driver = FakeDriver(handler)
    mgr = JobManager(driver, FakeLogStore(), FakeRuntimeConfigManager())
    await mgr.start()
    try:
        res = await mgr.submit_and_wait(_make_request("use echo", tools=tools), "ip")
        assert len(driver.calls) == 2
        assert driver.calls[0]["new_chat"] is True
        assert driver.calls[1]["new_chat"] is False
        assert res.stop_reason == "tool_use"
        assert len(res.tool_calls) == 1
        assert res.tool_calls[0]["name"] == "echo"
        assert res.tool_calls[0]["input"] == {"text": "fixed"}
    finally:
        await mgr.stop()


@pytest.mark.asyncio
async def test_tool_validation_retry_fallback_to_plain_text() -> None:
    tools = [
        ToolDef(
            name="echo",
            description="Echo text",
            input_schema={
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
        )
    ]

    async def handler(idx: int, prompt: str, new_chat: bool, cancel_check: Any) -> str:
        return '@@TOOL_CALL@@{"name": "still_invalid", "input": {}}@@END@@'

    driver = FakeDriver(handler)
    mgr = JobManager(driver, FakeLogStore(), FakeRuntimeConfigManager())
    await mgr.start()
    try:
        res = await mgr.submit_and_wait(_make_request("use echo", tools=tools), "ip")
        assert len(driver.calls) == 2
        assert res.stop_reason == "end_turn"
        assert res.tool_calls == []
        assert res.content_blocks == [
            {
                "type": "text",
                "text": '@@TOOL_CALL@@{"name": "still_invalid", "input": {}}@@END@@',
            }
        ]
    finally:
        await mgr.stop()


@pytest.mark.asyncio
async def test_log_full_prompts_flag_respected() -> None:
    async def handler(idx: int, prompt: str, new_chat: bool, cancel_check: Any) -> str:
        return "reply"

    log_store = FakeLogStore()
    cfg = RuntimeConfig(log_full_prompts=True)
    mgr = JobManager(FakeDriver(handler), log_store, FakeRuntimeConfigManager(cfg))
    await mgr.start()
    try:
        await mgr.submit_and_wait(_make_request("secret prompt text"), "ip")
        assert len(log_store.records) == 1
        assert log_store.records[0].full_prompt is not None
        assert "secret prompt text" in log_store.records[0].full_prompt
    finally:
        await mgr.stop()


@pytest.mark.asyncio
async def test_stop_logs_drained_queued_jobs_as_cancelled() -> None:
    gate = asyncio.Event()

    async def handler(idx: int, prompt: str, new_chat: bool, cancel_check: Any) -> str:
        await gate.wait()
        return "done"

    log_store = FakeLogStore()
    mgr = JobManager(FakeDriver(handler), log_store, FakeRuntimeConfigManager(), max_queue_size=5)
    await mgr.start()
    t1 = asyncio.create_task(mgr.submit_and_wait(_make_request("running"), "ip"))
    await asyncio.sleep(0.02)
    t2 = asyncio.create_task(mgr.submit_and_wait(_make_request("queued"), "ip"))
    await asyncio.sleep(0.02)

    await mgr.stop()
    with pytest.raises(JobCancelledError):
        await t2
    gate.set()
    with pytest.raises((JobCancelledError, asyncio.CancelledError)):
        await t1

    assert any(
        r.status == "cancelled" and r.error == "Server shutdown"
        for r in log_store.records
    )


@pytest.mark.asyncio
async def test_cancelled_queued_job_frees_capacity_and_restart_browser() -> None:
    gate = asyncio.Event()

    async def handler(idx: int, prompt: str, new_chat: bool, cancel_check: Any) -> str:
        for _ in range(50):
            if gate.is_set():
                return "ok"
            if cancel_check and await cancel_check():
                raise asyncio.CancelledError("cancelled")
            await asyncio.sleep(0.02)
        return "ok"

    driver = FakeDriver(handler)
    mgr = JobManager(driver, FakeLogStore(), FakeRuntimeConfigManager(), max_queue_size=1)
    await mgr.start()
    try:
        t1 = asyncio.create_task(mgr.submit_and_wait(_make_request("1"), "ip"))
        await asyncio.sleep(0.02)
        t2 = asyncio.create_task(mgr.submit_and_wait(_make_request("2"), "ip"))
        await asyncio.sleep(0.02)

        queued_id = next(iter(mgr._queue_deque)).job_id
        assert mgr.cancel(queued_id) is True
        with pytest.raises(JobCancelledError):
            await t2
        assert mgr.status()["queue_length"] == 0

        # Slot is freed immediately
        t3 = asyncio.create_task(mgr.submit_and_wait(_make_request("3"), "ip"))
        await asyncio.sleep(0.02)

        state = await mgr.restart_browser()
        assert driver.restarted == 1
        assert state["bridge_state"] == "ready"
        with pytest.raises(JobCancelledError):
            await t3
        with pytest.raises(JobCancelledError):
            await t1
    finally:
        await mgr.stop()


@pytest.mark.asyncio
async def test_event_redacts_secrets_and_correction_tokens_counted() -> None:
    tools = [
        ToolDef(
            name="echo",
            description="Echo",
            input_schema={
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
        )
    ]

    async def handler(idx: int, prompt: str, new_chat: bool, cancel_check: Any) -> str:
        if idx == 1:
            return '@@TOOL_CALL@@{"name": "bad", "input": {}}@@END@@'
        if idx == 2:
            return '@@TOOL_CALL@@{"name": "echo", "input": {"text": "ok"}}@@END@@'
        raise RuntimeError("leaked sk-ant-secret1234567890abcd")

    bus = FakeEventBus()
    mgr = JobManager(FakeDriver(handler), FakeLogStore(), FakeRuntimeConfigManager(), event_bus=bus)
    await mgr.start()
    try:
        res1 = await mgr.submit_and_wait(_make_request("use echo", tools=tools), "ip")
        assert res1.stop_reason == "tool_use"
        # Input tokens must include correction prompt chars as well as original prompt
        assert res1.tokens_est["input"] > (len("use echo") // 4)

        with pytest.raises(RuntimeError):
            await mgr.submit_and_wait(_make_request("fail"), "ip")
        failed_events = [data for ev, data in bus.events if ev == "job_failed"]
        assert failed_events
        assert "sk-ant-secret" not in failed_events[-1]["error"]
        assert "[REDACTED]" in failed_events[-1]["error"]
    finally:
        await mgr.stop()


@pytest.mark.asyncio
async def test_empty_reply_retries_once_and_fails_without_pausing_if_still_empty() -> None:
    calls_mode = "recover"

    async def handler(idx: int, prompt: str, new_chat: bool, cancel_check: Any) -> str:
        if calls_mode == "recover" and idx == 1:
            return ""
        if calls_mode == "recover" and idx == 2:
            return "recovered reply"
        return ""

    driver = FakeDriver(handler)
    mgr = JobManager(driver, FakeLogStore(), FakeRuntimeConfigManager())
    await mgr.start()
    try:
        res = await mgr.submit_and_wait(_make_request("hello"), "ip")
        assert res.reply_text == "recovered reply"
        assert len(driver.calls) == 2

        calls_mode = "always_empty"
        driver.calls.clear()
        with pytest.raises(BrowserUnavailableError) as exc_info:
            await mgr.submit_and_wait(_make_request("hello again"), "ip")
        assert len(driver.calls) == 2
        assert exc_info.value.bridge_state == "ready"
        assert mgr.status()["paused"] is False
    finally:
        await mgr.stop()
