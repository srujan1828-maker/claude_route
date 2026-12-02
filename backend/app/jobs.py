"""FIFO job queue, single-browser lock, retry, cancellation, and audit logging."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from app.bridge.prompt_builder import BuiltPrompt, build_prompt
from app.bridge.tool_protocol import build_correction_prompt, parse_reply
from app.bridge.webchat import BrowserUnavailableError
from app.models import CurrentJobInfo, LogRecord, MessagesRequest, RequestSummary, RuntimeConfig
from app.providers.clients import (
    ProviderAuthError,
    ProviderConfigError,
    ProviderQuotaError,
    ProviderTransientError,
    execute_api_provider,
)

try:
    from app.storage.redaction import redact_secrets
except ImportError:  # pragma: no cover

    def redact_secrets(text: str | None) -> str:
        return text or ""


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
    cancelled: bool = False
    logged: bool = False
    built: BuiltPrompt | None = None
    task: asyncio.Task[Any] | None = None


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _consume_future_exception(fut: asyncio.Future[Any]) -> None:
    """Prevent 'Future exception was never retrieved' warnings on cancelled jobs."""
    if not fut.cancelled():
        with contextlib.suppress(BaseException):
            _ = fut.exception()


class JobManager:
    """Coordinates a single Playwright driver behind a bounded FIFO queue."""

    def __init__(
        self,
        driver: Any,
        log_store: Any = None,
        runtime_config: Any = None,
        event_bus: Any = None,
        max_queue_size: int = 20,
        provider_manager: Any = None,
        obsidian_brain: Any = None,
    ) -> None:
        self._driver = driver
        self._log_store = log_store
        self._runtime_config = runtime_config
        self._event_bus = event_bus
        self._max_queue_size = max(1, int(max_queue_size))
        self._provider_manager = provider_manager
        self._obsidian_brain = obsidian_brain

        self._browser_lock = asyncio.Lock()
        self._queue_deque: deque[_QueuedJob] = deque()
        self._queue_cond: asyncio.Condition | None = None
        self._jobs: dict[str, _QueuedJob] = {}
        self._active_jobs: dict[str, tuple[CurrentJobInfo, float]] = {}
        self._concurrent_tasks: set[asyncio.Task[Any]] = set()
        self._active_job: _QueuedJob | None = None
        self._worker_task: asyncio.Task[None] | None = None
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._running = False

        self._paused = False
        self._pause_reason: str | None = None
        self._current_job: CurrentJobInfo | None = None
        self._current_started_mono: float | None = None
        self._last_successful_reply_at: str | None = None

    def _refresh_current_job(self) -> None:
        if not self._active_jobs:
            self._current_job = None
            self._current_started_mono = None
            return
        info, started_mono = next(iter(self._active_jobs.values()))
        self._current_job = info
        self._current_started_mono = started_mono

    def _get_cond(self) -> asyncio.Condition:
        if self._queue_cond is None:
            self._queue_cond = asyncio.Condition()
        return self._queue_cond

    def _track_task(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    def _get_runtime_config(self) -> RuntimeConfig:
        if self._runtime_config is None:
            return RuntimeConfig()
        if hasattr(self._runtime_config, "get"):
            return self._runtime_config.get()
        return self._runtime_config

    def _sanitize_event_data(self, data: dict[str, Any] | None) -> dict[str, Any]:
        if not data:
            return {}
        sanitized: dict[str, Any] = {}
        for key, val in data.items():
            if isinstance(val, str) and key in {"error", "reason", "message"}:
                sanitized[key] = redact_secrets(val)
            else:
                sanitized[key] = val
        return sanitized

    async def _emit_event(self, event_type: str, data: dict[str, Any] | None = None) -> None:
        if self._event_bus is None:
            return
        try:
            payload = self._sanitize_event_data(data)
            res = self._event_bus.emit(event_type, payload)
            if inspect.isawaitable(res):
                await res
        except Exception:
            logger.exception("Failed to emit event %s", event_type)

    def _schedule_event(self, event_type: str, data: dict[str, Any] | None = None) -> None:
        if self._event_bus is None:
            return
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop()
            self._track_task(self._emit_event(event_type, data))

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
        provider_id: str | None = None,
        provider_name: str | None = None,
        failover_from: str | None = None,
    ) -> None:
        if job.logged:
            return
        job.logged = True

        cfg = self._get_runtime_config()
        built = job.built
        if built is None:
            built = build_prompt(
                job.request,
                max_tool_result_chars=cfg.max_tool_result_chars,
                max_prompt_chars=getattr(cfg, "max_prompt_chars", 48000),
            )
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
            provider_id=provider_id,
            provider_name=provider_name,
            failover_from=failover_from,
        )
        await self._append_log(record)

    async def _drain_queue(self, reason: str) -> None:
        """Cancel and finalize all waiting queued jobs."""
        cond = self._get_cond()
        async with cond:
            drained = list(self._queue_deque)
            self._queue_deque.clear()
            cond.notify_all()

        for job in drained:
            job.cancelled = True
            if not job.future.done():
                job.future.set_exception(JobCancelledError(reason))
            self._jobs.pop(job.job_id, None)
            elapsed = int((time.monotonic() - job.queued_mono) * 1000)
            await self._finalize_log(
                job,
                status="cancelled",
                latency_ms=elapsed,
                error=reason,
            )
            await self._emit_event("job_cancelled", {"job_id": job.job_id})

    async def start(self) -> None:
        """Start the background FIFO worker task."""
        if self._running and self._worker_task is not None and not self._worker_task.done():
            return
        self._running = True
        self._get_cond()
        self._worker_task = asyncio.create_task(self._worker_loop(), name="webchat-job-worker")

    async def stop(self) -> None:
        """Stop the worker task and cancel/log any pending jobs."""
        self._running = False
        await self._drain_queue("Server shutdown")

        if self._active_job is not None:
            self._active_job.cancelled = True

        for job in list(self._jobs.values()):
            job.cancelled = True

        if self._worker_task is not None:
            self._worker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker_task
            self._worker_task = None

        if self._concurrent_tasks:
            concurrent = list(self._concurrent_tasks)
            for task in concurrent:
                task.cancel()
            await asyncio.gather(*concurrent, return_exceptions=True)

        if self._background_tasks:
            pending = list(self._background_tasks)
            await asyncio.gather(*pending, return_exceptions=True)

    def pause(self, reason: str = "manual") -> None:
        """Pause the bridge queue so new requests are rejected until resumed."""
        was_paused = self._paused
        self._paused = True
        self._pause_reason = reason
        if not was_paused:
            self._schedule_event("paused", {"reason": reason})

    async def resume(self) -> tuple[bool, str]:
        """Check driver health under browser lock and resume only if ready."""
        async with self._browser_lock:
            if hasattr(self._driver, "check_health"):
                state = str(await self._driver.check_health())
            elif hasattr(self._driver, "get_state"):
                state = str(self._driver.get_state().get("bridge_state", "ready"))
            else:
                state = "ready"

            if state != "ready":
                self._paused = True
                self._pause_reason = state
                return False, state

            was_paused = self._paused
            self._paused = False
            self._pause_reason = None
            if was_paused:
                await self._emit_event("resumed", {})
            return True, "ready"

    async def restart_browser(self) -> dict[str, Any]:
        """Cancel pending/active jobs, restart the browser under lock, and return driver state."""
        await self._drain_queue("Browser restarting")
        if self._active_job is not None:
            self._active_job.cancelled = True

        async with self._browser_lock:
            if hasattr(self._driver, "restart"):
                await self._driver.restart()
            if hasattr(self._driver, "get_state"):
                return dict(self._driver.get_state())
            return {}

    async def switch_target_site(self, target_site: str) -> dict[str, Any]:
        """Switch the driver target site safely under the browser lock."""
        async with self._browser_lock:
            if hasattr(self._driver, "switch_target_site"):
                return dict(await self._driver.switch_target_site(target_site))
            if hasattr(self._driver, "get_state"):
                return dict(self._driver.get_state())
            return {}

    def cancel(self, job_id: str) -> bool:
        """Cancel a queued or currently running job by ID."""
        job = self._jobs.get(job_id)
        if job is None:
            return False
        if job.cancelled:
            return True

        job.cancelled = True
        if job in self._queue_deque:
            with contextlib.suppress(ValueError):
                self._queue_deque.remove(job)
            self._jobs.pop(job_id, None)
            if not job.future.done():
                job.future.set_exception(JobCancelledError(f"Job {job_id} was cancelled."))
            elapsed = int((time.monotonic() - job.queued_mono) * 1000)
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop()
                self._track_task(
                    self._finalize_log(
                        job,
                        status="cancelled",
                        latency_ms=elapsed,
                        error="Cancelled while queued",
                    )
                )
                self._track_task(self._emit_event("job_cancelled", {"job_id": job_id}))
            return True

        if not job.future.done():
            job.future.set_exception(JobCancelledError(f"Job {job_id} was cancelled."))
        if job.task is not None and not job.task.done():
            job.task.cancel()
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
            "queue_length": len(self._queue_deque),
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

        candidates = (
            self._provider_manager.get_ordered_candidates()
            if self._provider_manager is not None
            else []
        )
        has_api_fallback = any(c.kind != "webchat" for c in candidates)
        top_is_api = bool(candidates and candidates[0].kind != "webchat")
        if not has_api_fallback and hasattr(self._driver, "get_state"):
            driver_state = self._driver.get_state().get("bridge_state")
            if driver_state in _AUTO_PAUSE_STATES:
                self.pause(reason=str(driver_state))
                raise BridgePausedError(f"Bridge is paused ({driver_state}).")

        if not top_is_api and not self._running:
            await self.start()

        loop = asyncio.get_running_loop()
        job_id = f"job_{uuid4().hex[:12]}"
        future = loop.create_future()
        future.add_done_callback(_consume_future_exception)
        job = _QueuedJob(
            job_id=job_id,
            request=request,
            client_ip_hash=client_ip_hash,
            queued_at=_utc_now_iso(),
            queued_mono=time.monotonic(),
            future=future,
        )

        if top_is_api:
            self._running = True
            max_concurrent = max(4, self._max_queue_size)
            if len(self._concurrent_tasks) >= max_concurrent:
                raise QueueOverloadedError(
                    f"Concurrent API limit reached (max={max_concurrent})."
                )
            self._jobs[job_id] = job
            task = asyncio.create_task(
                self._run_concurrent_job(job),
                name=f"api-job-{job_id}",
            )
            job.task = task
            self._concurrent_tasks.add(task)
            task.add_done_callback(self._concurrent_tasks.discard)
            queue_len = len(self._queue_deque)
        else:
            cond = self._get_cond()
            async with cond:
                if len(self._queue_deque) >= self._max_queue_size:
                    raise QueueOverloadedError(
                        f"Job queue is full (max_queue_size={self._max_queue_size})."
                    )
                self._queue_deque.append(job)
                self._jobs[job_id] = job
                queue_len = len(self._queue_deque)
                cond.notify()

        await self._emit_event(
            "job_queued",
            {"job_id": job_id, "queue_length": queue_len},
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

    async def _pop_next_job(self) -> _QueuedJob | None:
        cond = self._get_cond()
        async with cond:
            while self._running and not self._queue_deque:
                await cond.wait()
            if not self._running:
                return None
            return self._queue_deque.popleft()

    async def _worker_loop(self) -> None:
        """Process queued jobs strictly sequentially under the single browser lock."""
        while self._running:
            job = await self._pop_next_job()
            if job is None:
                break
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
                        "job_failed", {"job_id": job.job_id, "error": redact_secrets(str(err))}
                    )
                    if not job.future.done():
                        job.future.set_exception(err)
                    continue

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
                self._jobs.pop(job.job_id, None)

    async def _run_concurrent_job(self, job: _QueuedJob) -> None:
        """Execute an API-provider job concurrently without blocking on the browser queue."""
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
                if not job.future.done():
                    job.future.set_exception(JobCancelledError(f"Job {job.job_id} was cancelled."))
                return

            if self._paused:
                err = BridgePausedError(
                    f"Bridge is paused ({self._pause_reason or 'manual'})."
                )
                elapsed = int((time.monotonic() - job.queued_mono) * 1000)
                await self._finalize_log(
                    job, status="failed", latency_ms=elapsed, error=str(err)
                )
                await self._emit_event(
                    "job_failed", {"job_id": job.job_id, "error": redact_secrets(str(err))}
                )
                if not job.future.done():
                    job.future.set_exception(err)
                return

            await self._execute_job(job)
        except asyncio.CancelledError:
            if not job.future.done():
                job.future.set_exception(JobCancelledError(f"Job {job.job_id} was cancelled."))
        except Exception as exc:
            logger.exception("Unexpected error in concurrent job %s", job.job_id)
            if not job.future.done():
                job.future.set_exception(exc)
        finally:
            self._jobs.pop(job.job_id, None)

    async def _run_locked_webchat_attempt(
        self,
        job: _QueuedJob,
        built: BuiltPrompt,
        cfg: RuntimeConfig,
        cancel_check: Callable[[], Awaitable[bool]],
        *,
        provider_target_site: str | None = None,
        allow_site_switch: bool = False,
        require_ready_before_run: bool = False,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str, str, int, int]:
        """Acquire the single browser lock around any WebChat driver interaction."""
        async with self._browser_lock:
            if await cancel_check():
                raise asyncio.CancelledError("Job cancelled before browser execution.")
            self._active_job = job
            try:
                desired_site = provider_target_site or cfg.target_site
                if (
                    allow_site_switch
                    and desired_site
                    and hasattr(self._driver, "switch_target_site")
                ):
                    current_site = (
                        self._driver.get_state().get("target_site")
                        if hasattr(self._driver, "get_state")
                        else None
                    )
                    should_switch = (
                        bool(provider_target_site) and provider_target_site != current_site
                    ) or (
                        not provider_target_site
                        and bool(current_site)
                        and cfg.target_site != current_site
                    )
                    if should_switch:
                        try:
                            sw = self._driver.switch_target_site(desired_site)
                            if inspect.isawaitable(sw):
                                await sw
                        except ValueError as exc:
                            raise BrowserUnavailableError(
                                str(exc), bridge_state="error"
                            ) from exc
                if require_ready_before_run and hasattr(self._driver, "get_state"):
                    dstate = str(self._driver.get_state().get("bridge_state", "ready"))
                    if dstate != "ready":
                        raise BrowserUnavailableError(
                            f"WebChat driver is {dstate}",
                            bridge_state=dstate,
                        )
                return await self._run_webchat_attempt(job, built, cfg, cancel_check)
            finally:
                self._active_job = None

    async def _run_webchat_attempt(
        self,
        job: _QueuedJob,
        built: BuiltPrompt,
        cfg: RuntimeConfig,
        cancel_check: Callable[[], Awaitable[bool]],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str, str, int, int]:
        new_chat = cfg.conversation_mode == "new_chat"
        total_input_chars = len(built.prompt_text)

        raw_reply = await self._driver.send_prompt(
            built.prompt_text,
            new_chat=new_chat,
            timeout_s=cfg.reply_timeout_seconds,
            stable_s=cfg.reply_stable_seconds,
            cancel_check=cancel_check,
        )

        if not raw_reply.strip():
            if await cancel_check():
                raise asyncio.CancelledError("Job cancelled before empty-reply retry.")
            logger.warning("Job %s received empty reply; retrying once", job.job_id)
            await asyncio.sleep(0.25)
            total_input_chars += len(built.prompt_text)
            raw_reply = await self._driver.send_prompt(
                built.prompt_text,
                new_chat=new_chat,
                timeout_s=cfg.reply_timeout_seconds,
                stable_s=cfg.reply_stable_seconds,
                cancel_check=cancel_check,
            )
            if not raw_reply.strip():
                raise BrowserUnavailableError(
                    "Webchat returned an empty reply after retry.",
                    bridge_state="ready",
                )

        parsed = parse_reply(raw_reply, job.request.tools)
        if parsed.validation_errors:
            correction_prompt = build_correction_prompt(
                parsed.validation_errors, job.request.tools
            )
            total_input_chars += len(correction_prompt)
            retry_reply = await self._driver.send_prompt(
                correction_prompt,
                new_chat=False,
                timeout_s=cfg.reply_timeout_seconds,
                stable_s=cfg.reply_stable_seconds,
                cancel_check=cancel_check,
            )
            retry_parsed = parse_reply(retry_reply, job.request.tools)
            raw_reply = retry_reply
            if not retry_parsed.validation_errors:
                parsed = retry_parsed
            else:
                parsed.content_blocks = [{"type": "text", "text": retry_reply}]
                parsed.tool_calls = []
                parsed.stop_reason = "end_turn"

        in_tokens = max(1, total_input_chars // 4)
        out_tokens = max(1, len(raw_reply) // 4)
        return (
            parsed.content_blocks,
            parsed.tool_calls,
            parsed.stop_reason,
            raw_reply,
            in_tokens,
            out_tokens,
        )

    async def _execute_job(self, job: _QueuedJob) -> None:
        started_mono = time.monotonic()
        info = CurrentJobInfo(
            id=job.job_id,
            status="running",
            queued_at=job.queued_at,
            started_at=_utc_now_iso(),
            elapsed_ms=0,
        )
        self._active_jobs[job.job_id] = (info, started_mono)
        self._refresh_current_job()
        try:
            await self._execute_job_inner(job, started_mono)
        finally:
            self._active_jobs.pop(job.job_id, None)
            self._refresh_current_job()
            self._jobs.pop(job.job_id, None)

    async def _execute_job_inner(self, job: _QueuedJob, started_mono: float) -> None:
        await self._emit_event(
            "job_started",
            {"job_id": job.job_id, "model": job.request.model},
        )

        cfg = self._get_runtime_config()
        base_built = build_prompt(
            job.request,
            max_tool_result_chars=cfg.max_tool_result_chars,
            max_prompt_chars=getattr(cfg, "max_prompt_chars", 48000),
        )
        obsidian_context = ""
        if self._obsidian_brain is not None and getattr(cfg, "obsidian_enabled", True):
            try:
                obsidian_context = self._obsidian_brain.build_context_snippet(
                    base_built.last_user_text,
                    max_chars=getattr(cfg, "obsidian_max_context_chars", 4000),
                )
            except Exception as obs_exc:
                logger.warning("Obsidian context read failed: %s", obs_exc)
                obsidian_context = ""
        built = (
            build_prompt(
                job.request,
                max_tool_result_chars=cfg.max_tool_result_chars,
                max_prompt_chars=getattr(cfg, "max_prompt_chars", 48000),
                extra_context=obsidian_context,
            )
            if obsidian_context
            else base_built
        )
        job.built = built

        async def _cancel_check() -> bool:
            return job.cancelled

        used_provider_id: str | None = None
        used_provider_name: str | None = None
        used_provider_model: str = job.request.model
        failover_from: str | None = None

        try:
            if await _cancel_check():
                raise asyncio.CancelledError("Job cancelled before prompt submission.")

            if self._provider_manager is None:
                (
                    content_blocks,
                    tool_calls,
                    stop_reason,
                    raw_reply,
                    in_tokens,
                    out_tokens,
                ) = await self._run_locked_webchat_attempt(job, built, cfg, _cancel_check)
            else:
                candidates = self._provider_manager.get_ordered_candidates()
                if not candidates:
                    raise BrowserUnavailableError(
                        "All configured AI providers are disabled, cooling down, or "
                        "out of tokens. Add or reset a provider in the dashboard.",
                        bridge_state="error",
                    )

                auto_failover = getattr(cfg, "auto_failover", True)
                content_blocks = []
                tool_calls = []
                stop_reason = "end_turn"
                raw_reply = ""
                in_tokens = 0
                out_tokens = 0
                succeeded = False

                for idx, prov in enumerate(candidates):
                    if await _cancel_check():
                        raise asyncio.CancelledError("Job cancelled during failover.")
                    has_next = auto_failover and (idx + 1 < len(candidates))
                    try:
                        if prov.kind == "webchat":
                            (
                                content_blocks,
                                tool_calls,
                                stop_reason,
                                raw_reply,
                                in_tokens,
                                out_tokens,
                            ) = await self._run_locked_webchat_attempt(
                                job,
                                built,
                                cfg,
                                _cancel_check,
                                provider_target_site=prov.target_site,
                                allow_site_switch=True,
                                require_ready_before_run=has_next,
                            )
                        else:
                            api_res = await execute_api_provider(
                                prov,
                                job.request,
                                obsidian_context=obsidian_context,
                                timeout_s=float(cfg.reply_timeout_seconds),
                                max_tool_result_chars=cfg.max_tool_result_chars,
                            )
                            content_blocks = api_res.content_blocks
                            tool_calls = api_res.tool_calls
                            stop_reason = api_res.stop_reason
                            raw_reply = api_res.reply_text
                            in_tokens = api_res.input_tokens or max(
                                1, len(built.prompt_text) // 4
                            )
                            out_tokens = api_res.output_tokens or max(1, len(raw_reply) // 4)

                        _, became_exhausted = self._provider_manager.record_usage(
                            prov.id,
                            input_tokens=in_tokens,
                            output_tokens=out_tokens,
                        )
                        if became_exhausted:
                            await self._emit_event(
                                "provider_exhausted",
                                {"provider_id": prov.id, "provider_name": prov.name},
                            )
                        used_provider_id = prov.id
                        used_provider_name = prov.name
                        used_provider_model = prov.model or job.request.model
                        succeeded = True
                        break
                    except asyncio.CancelledError:
                        raise
                    except (
                        ProviderQuotaError,
                        ProviderAuthError,
                        ProviderConfigError,
                        ProviderTransientError,
                        BrowserUnavailableError,
                        TimeoutError,
                    ) as exc:
                        reason = redact_secrets(str(exc))
                        if isinstance(exc, ProviderQuotaError):
                            if exc.is_permanent:
                                self._provider_manager.mark_exhausted(prov.id, reason)
                            else:
                                self._provider_manager.mark_cooldown(
                                    prov.id, exc.retry_after_s, reason
                                )
                        elif isinstance(exc, (ProviderAuthError, ProviderConfigError)):
                            self._provider_manager.mark_exhausted(prov.id, reason)
                        elif (
                            isinstance(exc, BrowserUnavailableError)
                            and exc.bridge_state in _AUTO_PAUSE_STATES
                        ):
                            self._provider_manager.mark_cooldown(prov.id, 120.0, reason)
                        else:
                            self._provider_manager.mark_cooldown(prov.id, 45.0, reason)

                        if not has_next:
                            raise

                        next_prov = candidates[idx + 1]
                        if failover_from is None:
                            failover_from = prov.name
                        logger.warning(
                            "Provider %s failed (%s); failing over to %s",
                            prov.name,
                            reason,
                            next_prov.name,
                        )
                        if (
                            self._obsidian_brain is not None
                            and getattr(cfg, "obsidian_enabled", True)
                        ):
                            try:
                                self._obsidian_brain.record_failover_handoff(
                                    from_provider=prov.name,
                                    to_provider=next_prov.name,
                                    reason=reason,
                                    last_user_text=built.last_user_text,
                                )
                                obsidian_context = self._obsidian_brain.build_context_snippet(
                                    built.last_user_text,
                                    max_chars=getattr(cfg, "obsidian_max_context_chars", 4000),
                                )
                                await self._emit_event(
                                    "obsidian_updated",
                                    {"path": "Handoffs/Latest-Handoff.md"},
                                )
                            except Exception as obs_exc:
                                logger.warning("Obsidian failover handoff failed: %s", obs_exc)
                        await self._emit_event(
                            "provider_switched",
                            {
                                "job_id": job.job_id,
                                "from_provider": prov.name,
                                "to_provider": next_prov.name,
                                "reason": reason,
                            },
                        )

                if not succeeded:  # pragma: no cover
                    raise BrowserUnavailableError(
                        "No provider completed request.", bridge_state="error"
                    )

            if (
                self._obsidian_brain is not None
                and getattr(cfg, "obsidian_enabled", True)
                and (tool_calls or len(raw_reply) >= 40)
            ):
                try:
                    self._obsidian_brain.record_turn_summary(
                        provider_name=used_provider_name or "WebChat",
                        model=used_provider_model,
                        last_user_text=built.last_user_text,
                        tool_calls=tool_calls,
                        reply_text=raw_reply,
                        tokens_in=in_tokens,
                        tokens_out=out_tokens,
                    )
                    await self._emit_event(
                        "obsidian_updated",
                        {"path": "Handoffs/Latest-Handoff.md"},
                    )
                except Exception as obs_exc:
                    logger.warning("Obsidian turn summary write failed: %s", obs_exc)

            latency_ms = int((time.monotonic() - started_mono) * 1000)
            tokens_est = {"input": in_tokens, "output": out_tokens}
            self._last_successful_reply_at = _utc_now_iso()

            await self._finalize_log(
                job,
                status="done",
                reply_text=raw_reply,
                tool_calls=tool_calls,
                stop_reason=stop_reason,
                tokens_est=tokens_est,
                latency_ms=latency_ms,
                provider_id=used_provider_id,
                provider_name=used_provider_name,
                failover_from=failover_from,
            )
            await self._emit_event(
                "job_finished",
                {
                    "job_id": job.job_id,
                    "latency_ms": latency_ms,
                    "stop_reason": stop_reason,
                    "tool_calls": len(tool_calls),
                    "provider_name": used_provider_name,
                    "failover_from": failover_from,
                },
            )

            result = JobResult(
                job_id=job.job_id,
                content_blocks=content_blocks,
                stop_reason=stop_reason,
                tool_calls=tool_calls,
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
            safe_err = redact_secrets(str(exc))
            await self._finalize_log(
                job,
                status="failed",
                latency_ms=latency_ms,
                error=safe_err,
            )
            await self._emit_event(
                "job_failed",
                {
                    "job_id": job.job_id,
                    "error": safe_err,
                    "bridge_state": exc.bridge_state,
                },
            )
            if not job.future.done():
                job.future.set_exception(exc)

        except Exception as exc:
            latency_ms = int((time.monotonic() - started_mono) * 1000)
            safe_err = redact_secrets(str(exc))
            await self._finalize_log(
                job,
                status="failed",
                latency_ms=latency_ms,
                error=safe_err,
            )
            await self._emit_event(
                "job_failed",
                {"job_id": job.job_id, "error": safe_err},
            )
            if not job.future.done():
                job.future.set_exception(exc)
