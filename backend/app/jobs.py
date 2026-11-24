"""FIFO job queue, single-browser lock, retry, cancellation, and audit logging."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from app.bridge.prompt_builder import BuiltPrompt, build_prompt
from app.bridge.tool_protocol import build_correction_prompt, parse_reply
from app.bridge.webchat import BrowserUnavailableError
from app.models import CurrentJobInfo, LogRecord, MessagesRequest, RequestSummary, RuntimeConfig

logger = logging.getLogger(__name__)

_AUTO_PAUSE_STATES = frozenset({"logged_out", "captcha", "rate_limited"})


class QueueOverloadedError(RuntimeError):
    """Raised when the job queue has reached max_queue_size."""


class BridgePausedError(RuntimeError):
    """Raised when the bridge queue is paused."""


class JobCancelledError(RuntimeError):
    """Raised when a queued or running job is cancelled."""


@dataclass
class JobResult:
    """Completed execution result returned to /v1/messages."""

    job_id: str
    content_blocks: list[dict[str, Any]]
    stop_reason: str
    tool_calls: list[dict[str, Any]]
    reply_text: str
    tokens_est: dict[str, int]
    latency_ms: int


@dataclass
class _QueuedJob:
    job_id: str
    request: MessagesRequest
    client_ip_hash: str
    queued_at: str
    queued_mono: float
    future: asyncio.Future[JobResult]
    is_disconnected: Callable[[], Awaitable[bool]] | None = None
    cancelled: bool = False
    logged: bool = False
    built: BuiltPrompt | None = None
    extra_fields: dict[str, Any] = field(default_factory=dict)


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


class JobManager:
    """Coordinates a single Playwright driver behind a bounded FIFO queue."""

    def __init__(
        self,
        driver: Any,
        log_store: Any = None,
        runtime_config: Any = None,
        event_bus: Any = None,
        max_queue_size: int = 20,
    ) -> None:
        self._driver = driver
        self._log_store = log_store
        self._runtime_config = runtime_config
        self._event_bus = event_bus
        self._max_queue_size = max(1, int(max_queue_size))

        self._browser_lock = asyncio.Lock()
        self._queue: asyncio.Queue[_QueuedJob] = asyncio.Queue(maxsize=self._max_queue_size)
        self._jobs: dict[str, _QueuedJob] = {}
        self._worker_task: asyncio.Task[None] | None = None
        self._running = False

        self._paused = False
        self._pause_reason: str | None = None
        self._current_job: CurrentJobInfo | None = None
        self._current_started_mono: float | None = None
        self._last_successful_reply_at: str | None = None

    def _get_runtime_config(self) -> RuntimeConfig:
        if self._runtime_config is None:
            return RuntimeConfig()
        if hasattr(self._runtime_config, "get"):
            return self._runtime_config.get()
        return self._runtime_config

    async def _emit_event(self, event_type: str, data: dict[str, Any] | None = None) -> None:
        if self._event_bus is None:
            return
        try:
            res = self._event_bus.emit(event_type, data or {})
            if inspect.isawaitable(res):
                await res
        except Exception:
            logger.exception("Failed to emit event %s", event_type)

    def _schedule_event(self, event_type: str, data: dict[str, Any] | None = None) -> None:
        if self._event_bus is None:
            return
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._emit_event(event_type, data))
        except RuntimeError:
            pass

    async def _append_log(self, record: LogRecord) -> None:
        if self._log_store is None:
            return
        try:
            res = self._log_store.append(record)
            if inspect.isawaitable(res):
                await res
        except Exception:
            logger.exception("Failed to append LogRecord %s", record.id)

    async def _finalize_log(
        self,
        job: _QueuedJob,
        *,
        status: str,
        reply_text: str = "",
        tool_calls: list[dict[str, Any]] | None = None,
        stop_reason: str = "end_turn",
        tokens_est: dict[str, int] | None = None,
        latency_ms: int = 0,
        error: str | None = None,
    ) -> None:
        if job.logged:
            return
        job.logged = True

        cfg = self._get_runtime_config()
        built = job.built
        if built is None:
            built = build_prompt(job.request, max_tool_result_chars=cfg.max_tool_result_chars)
            job.built = built

        record = LogRecord(
            id=job.job_id,
            ts=_utc_now_iso(),
            client_ip_hash=job.client_ip_hash,
            model=job.request.model,
            request=RequestSummary(
                system_chars=built.system_chars,
                n_messages=built.n_messages,
                n_tools=built.n_tools,
                last_user_text=built.last_user_text,
            ),
            prompt_chars=len(built.prompt_text),
            full_prompt=built.prompt_text if cfg.log_full_prompts else None,
            reply_text=reply_text,
            tool_calls=tool_calls or [],
            stop_reason=stop_reason,
            tokens_est=tokens_est or {"input": max(1, len(built.prompt_text) // 4), "output": 0},
            latency_ms=latency_ms,
            status=status,  # type: ignore[arg-type]
            error=error,
        )
        await self._append_log(record)

    async def start(self) -> None:
        """Start the background FIFO worker task."""
        if self._running and self._worker_task is not None and not self._worker_task.done():
            return
        self._running = True
        self._worker_task = asyncio.create_task(self._worker_loop(), name="webchat-job-worker")

    async def stop(self) -> None:
        """Stop the worker task and cancel any pending jobs."""
        self._running = False
        while not self._queue.empty():
            try:
                job = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            job.cancelled = True
            if not job.future.done():
                job.future.set_exception(JobCancelledError("Job manager shutting down."))
            self._queue.task_done()
            self._jobs.pop(job.job_id, None)

        if self._worker_task is not None:
            self._worker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker_task
            self._worker_task = None

    def pause(self, reason: str = "manual") -> None:
        """Pause the bridge queue so new requests are rejected until resumed."""
        was_paused = self._paused
        self._paused = True
        self._pause_reason = reason
        if not was_paused:
            self._schedule_event("paused", {"reason": reason})

    def resume(self) -> None:
        """Resume the bridge queue."""
        was_paused = self._paused
        self._paused = False
        self._pause_reason = None
        if was_paused:
            self._schedule_event("resumed", {})

    def cancel(self, job_id: str) -> bool:
        """Cancel a queued or currently running job by ID."""
        job = self._jobs.get(job_id)
        if job is None:
            return False
        if job.cancelled:
            return True
        job.cancelled = True
        if not job.future.done():
            job.future.set_exception(JobCancelledError(f"Job {job_id} was cancelled."))
        return True

    def status(self) -> dict[str, Any]:
        """Return live queue, worker, and pause status."""
        current_dict: dict[str, Any] | None = None
        if self._current_job is not None:
            elapsed = (
                int((time.monotonic() - self._current_started_mono) * 1000)
                if self._current_started_mono is not None
                else 0
            )
            current_dict = self._current_job.model_copy(
                update={"elapsed_ms": elapsed}
            ).model_dump()

        return {
            "queue_length": self._queue.qsize(),
            "current_job": current_dict,
            "paused": self._paused,
            "pause_reason": self._pause_reason,
            "last_successful_reply_at": self._last_successful_reply_at,
        }

    async def submit_and_wait(
        self,
        request: MessagesRequest,
        client_ip_hash: str,
        is_disconnected: Callable[[], Awaitable[bool]] | None = None,
    ) -> JobResult:
        """Enqueue a MessagesRequest and wait until the browser finishes or errors."""
        if self._paused:
            raise BridgePausedError(
                f"Bridge is paused ({self._pause_reason or 'manual'})."
            )

        if hasattr(self._driver, "get_state"):
            driver_state = self._driver.get_state().get("bridge_state")
            if driver_state in _AUTO_PAUSE_STATES:
                self.pause(reason=str(driver_state))
                raise BridgePausedError(f"Bridge is paused ({driver_state}).")

        if not self._running:
            await self.start()

        loop = asyncio.get_running_loop()
        job_id = f"job_{uuid4().hex[:12]}"
        job = _QueuedJob(
            job_id=job_id,
            request=request,
            client_ip_hash=client_ip_hash,
            queued_at=_utc_now_iso(),
            queued_mono=time.monotonic(),
            future=loop.create_future(),
            is_disconnected=is_disconnected,
        )

        try:
            self._queue.put_nowait(job)
        except asyncio.QueueFull as exc:
            raise QueueOverloadedError(
                f"Job queue is full (max_queue_size={self._max_queue_size})."
            ) from exc

        self._jobs[job_id] = job
        await self._emit_event(
            "job_queued",
            {"job_id": job_id, "queue_length": self._queue.qsize()},
        )

        disconnect_task: asyncio.Task[None] | None = None
        if is_disconnected is not None:

            async def _watch_disconnect() -> None:
                while not job.future.done() and not job.cancelled:
                    try:
                        if await is_disconnected():
                            self.cancel(job_id)
                            return
                    except Exception:
                        return
                    await asyncio.sleep(0.1)

            disconnect_task = asyncio.create_task(_watch_disconnect())

        try:
            return await asyncio.shield(job.future)
        except asyncio.CancelledError:
            self.cancel(job_id)
            raise
        finally:
            if disconnect_task is not None and not disconnect_task.done():
                disconnect_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await disconnect_task

    enqueue_and_wait = submit_and_wait

    async def _worker_loop(self) -> None:
        """Process queued jobs strictly sequentially under the single browser lock."""
        while self._running:
            job = await self._queue.get()
            try:
                if job.cancelled:
                    elapsed = int((time.monotonic() - job.queued_mono) * 1000)
                    await self._finalize_log(
                        job,
                        status="cancelled",
                        latency_ms=elapsed,
                        error="Cancelled before execution",
                    )
                    await self._emit_event("job_cancelled", {"job_id": job.job_id})
                    continue

                if self._paused:
                    err = BridgePausedError(
                        f"Bridge is paused ({self._pause_reason or 'manual'})."
                    )
                    elapsed = int((time.monotonic() - job.queued_mono) * 1000)
                    await self._finalize_log(
                        job, status="failed", latency_ms=elapsed, error=str(err)
                    )
                    await self._emit_event(
                        "job_failed", {"job_id": job.job_id, "error": str(err)}
                    )
                    if not job.future.done():
                        job.future.set_exception(err)
                    continue

                async with self._browser_lock:
                    await self._execute_job(job)
            except asyncio.CancelledError:
                if not job.future.done():
                    job.future.set_exception(JobCancelledError("Worker stopped."))
                raise
            except Exception as exc:
                logger.exception("Unexpected error in job worker for %s", job.job_id)
                if not job.future.done():
                    job.future.set_exception(exc)
            finally:
                self._current_job = None
                self._current_started_mono = None
                self._jobs.pop(job.job_id, None)
                self._queue.task_done()

    async def _execute_job(self, job: _QueuedJob) -> None:
        started_mono = time.monotonic()
        self._current_started_mono = started_mono
        self._current_job = CurrentJobInfo(
            id=job.job_id,
            status="running",
            queued_at=job.queued_at,
            started_at=_utc_now_iso(),
            elapsed_ms=0,
        )

        await self._emit_event(
            "job_started",
            {"job_id": job.job_id, "model": job.request.model},
        )

        cfg = self._get_runtime_config()
        built = build_prompt(job.request, max_tool_result_chars=cfg.max_tool_result_chars)
        job.built = built
        new_chat = cfg.conversation_mode == "new_chat"

        async def _cancel_check() -> bool:
            if job.cancelled:
                return True
            if job.is_disconnected is not None:
                try:
                    if await job.is_disconnected():
                        job.cancelled = True
                        return True
                except Exception:
                    return False
            return False

        try:
            if await _cancel_check():
                raise asyncio.CancelledError("Job cancelled before prompt submission.")

            raw_reply = await self._driver.send_prompt(
                built.prompt_text,
                new_chat=new_chat,
                timeout_s=cfg.reply_timeout_seconds,
                stable_s=cfg.reply_stable_seconds,
                cancel_check=_cancel_check,
            )

            parsed = parse_reply(raw_reply, job.request.tools)
            if parsed.validation_errors:
                correction_prompt = build_correction_prompt(
                    parsed.validation_errors, job.request.tools
                )
                retry_reply = await self._driver.send_prompt(
                    correction_prompt,
                    new_chat=False,
                    timeout_s=cfg.reply_timeout_seconds,
                    stable_s=cfg.reply_stable_seconds,
                    cancel_check=_cancel_check,
                )
                retry_parsed = parse_reply(retry_reply, job.request.tools)
                raw_reply = retry_reply
                if not retry_parsed.validation_errors:
                    parsed = retry_parsed
                else:
                    # Fallback to plain text on 2nd invalid attempt
                    parsed.content_blocks = [{"type": "text", "text": retry_reply}]
                    parsed.tool_calls = []
                    parsed.stop_reason = "end_turn"

            latency_ms = int((time.monotonic() - started_mono) * 1000)
            tokens_est = {
                "input": max(1, len(built.prompt_text) // 4),
                "output": max(1, len(raw_reply) // 4),
            }
            self._last_successful_reply_at = _utc_now_iso()

            await self._finalize_log(
                job,
                status="done",
                reply_text=raw_reply,
                tool_calls=parsed.tool_calls,
                stop_reason=parsed.stop_reason,
                tokens_est=tokens_est,
                latency_ms=latency_ms,
            )
            await self._emit_event(
                "job_finished",
                {
                    "job_id": job.job_id,
                    "latency_ms": latency_ms,
                    "stop_reason": parsed.stop_reason,
                    "tool_calls": len(parsed.tool_calls),
                },
            )

            result = JobResult(
                job_id=job.job_id,
                content_blocks=parsed.content_blocks,
                stop_reason=parsed.stop_reason,
                tool_calls=parsed.tool_calls,
                reply_text=raw_reply,
                tokens_est=tokens_est,
                latency_ms=latency_ms,
            )
            if not job.future.done():
                job.future.set_result(result)

        except asyncio.CancelledError:
            latency_ms = int((time.monotonic() - started_mono) * 1000)
            await self._finalize_log(
                job,
                status="cancelled",
                latency_ms=latency_ms,
                error="Job cancelled during execution",
            )
            await self._emit_event("job_cancelled", {"job_id": job.job_id})
            if not job.future.done():
                job.future.set_exception(JobCancelledError(f"Job {job.job_id} was cancelled."))
            if not self._running:
                raise

        except BrowserUnavailableError as exc:
            latency_ms = int((time.monotonic() - started_mono) * 1000)
            if exc.bridge_state in _AUTO_PAUSE_STATES:
                self.pause(reason=exc.bridge_state)
            await self._finalize_log(
                job,
                status="failed",
                latency_ms=latency_ms,
                error=str(exc),
            )
            await self._emit_event(
                "job_failed",
                {
                    "job_id": job.job_id,
                    "error": str(exc),
                    "bridge_state": exc.bridge_state,
                },
            )
            if not job.future.done():
                job.future.set_exception(exc)

        except Exception as exc:
            latency_ms = int((time.monotonic() - started_mono) * 1000)
            await self._finalize_log(
                job,
                status="failed",
                latency_ms=latency_ms,
                error=str(exc),
            )
            await self._emit_event(
                "job_failed",
                {"job_id": job.job_id, "error": str(exc)},
            )
            if not job.future.done():
                job.future.set_exception(exc)
