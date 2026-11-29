"""WebSocket driver delegating webchat automation to the Chrome Extension connector."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from fastapi import WebSocket

from app.bridge.webchat import BrowserUnavailableError, load_site_configs
from app.models import BridgeState

try:
    from app.storage.redaction import redact_secrets
except ImportError:  # pragma: no cover

    def redact_secrets(text: str | None) -> str:
        return text or ""


logger = logging.getLogger(__name__)

_VALID_STATES: set[str] = {
    "starting",
    "ready",
    "logged_out",
    "captcha",
    "rate_limited",
    "error",
}


class ExtensionBridgeDriver:
    """Driver proxy that executes prompts via a connected Chrome Extension tab."""

    def __init__(
        self,
        settings: Any = None,
        *,
        data_dir: Path | str | None = None,
        target_site: str | None = None,
        event_bus: Any = None,
        sites_path: Path | str | None = None,
    ) -> None:
        self.settings = settings
        raw_data_dir = data_dir or getattr(settings, "DATA_DIR", Path("/data"))
        self.data_dir = Path(raw_data_dir)
        self.target_site: str = target_site or str(getattr(settings, "TARGET_SITE", "chatgpt"))
        self.event_bus = event_bus
        self._explicit_sites_path = Path(sites_path) if sites_path is not None else None

        self._site_config: dict[str, Any] = {}
        self.target_url: str = ""
        self._reload_site_config()

        self._ws: WebSocket | None = None
        self._bridge_state: BridgeState = "error"
        self._last_error: str | None = (
            "Chrome extension is not connected. Load extension/ in Chrome and connect."
        )
        self._current_url: str = ""
        self._ext_version: str | None = None
        self._op_lock = asyncio.Lock()
        self._send_lock = asyncio.Lock()

        self._pending_jobs: dict[str, asyncio.Future[str]] = {}
        self._pending_health: dict[str, asyncio.Future[tuple[BridgeState, str, str | None]]] = {}
        self._pending_screenshots: dict[str, asyncio.Future[bytes]] = {}
        self._pending_reloads: dict[str, asyncio.Future[dict[str, Any]]] = {}

    def _reload_site_config(self) -> None:
        configs = load_site_configs(self.data_dir, self._explicit_sites_path)
        if self.target_site not in configs:
            raise ValueError(f"Unknown target site '{self.target_site}' in sites.json")
        self._site_config = dict(configs[self.target_site])
        self.target_url = str(self._site_config.get("url", ""))

    def list_available_sites(self) -> list[str]:
        """Return configured site names from sites.json (excluding template)."""
        configs = load_site_configs(self.data_dir, self._explicit_sites_path)
        return sorted(name for name in configs if name != "template")

    async def _emit_state_changed(self, state: BridgeState, reason: str | None = None) -> None:
        if self.event_bus is None:
            return
        payload: dict[str, Any] = {"bridge_state": state, "target_site": self.target_site}
        if reason:
            payload["reason"] = redact_secrets(reason)
        try:
            await self.event_bus.emit("state_changed", payload)
        except Exception:
            logger.exception("Failed to emit state_changed event")

    def _set_state(self, new_state: BridgeState, error: str | None = None) -> bool:
        changed = new_state != self._bridge_state
        self._bridge_state = new_state
        self._last_error = error
        return changed

    @property
    def is_connected(self) -> bool:
        return self._ws is not None

    def get_state(self) -> dict[str, Any]:
        """Return current extension driver state snapshot."""
        alive = self.is_connected
        if not alive:
            return {
                "bridge_state": "error",
                "browser_alive": False,
                "last_error": self._last_error
                or "Chrome extension is not connected. Load extension/ in Chrome and connect.",
                "target_site": self.target_site,
                "current_url": self._current_url,
                "ext_version": self._ext_version,
            }
        return {
            "bridge_state": self._bridge_state,
            "browser_alive": True,
            "last_error": self._last_error,
            "target_site": self.target_site,
            "current_url": self._current_url,
            "ext_version": self._ext_version,
        }

    async def start(self) -> None:
        """Reload site config and await incoming Chrome extension WebSocket connection."""
        self._reload_site_config()
        self._set_state(
            "error",
            "Chrome extension is not connected. Load extension/ in Chrome and connect.",
        )

    async def stop(self) -> None:
        """Fail pending requests and close any connected extension WebSocket."""
        ws = self._ws
        self._ws = None
        self._fail_all_pending(
            BrowserUnavailableError("Extension driver stopped.", bridge_state="error")
        )
        if ws is not None:
            with contextlib.suppress(Exception):
                await ws.close(code=1001, reason="Server shutting down")

    def _fail_all_pending(self, exc: Exception) -> None:
        for mapping in (
            self._pending_jobs,
            self._pending_health,
            self._pending_screenshots,
            self._pending_reloads,
        ):
            for fut in list(mapping.values()):
                if not fut.done():
                    fut.set_exception(exc)
            mapping.clear()

    async def _send_json(self, payload: dict[str, Any]) -> None:
        ws = self._ws
        if ws is None:
            raise BrowserUnavailableError(
                "Chrome extension is not connected.",
                bridge_state="error",
                selector="extension",
            )
        async with self._send_lock:
            await ws.send_json(payload)

    async def attach_socket(self, ws: WebSocket) -> None:
        """Attach a newly authenticated Chrome extension WebSocket."""
        old_ws = self._ws
        self._ws = ws
        if old_ws is not None and old_ws is not ws:
            with contextlib.suppress(Exception):
                await old_ws.close(code=4000, reason="Replaced by newer extension connection")
        changed = self._set_state("starting", None)
        if changed:
            await self._emit_state_changed("starting", "Chrome extension connected.")
        await self._send_json(
            {
                "type": "welcome",
                "target_site": self.target_site,
                "site_config": self._site_config,
            }
        )

    async def detach_socket(self, ws: WebSocket) -> None:
        """Detach a disconnected Chrome extension WebSocket and fail in-flight waits."""
        if self._ws is not ws:
            return
        self._ws = None
        msg = "Chrome extension disconnected."
        self._fail_all_pending(
            BrowserUnavailableError(msg, bridge_state="error", selector="extension")
        )
        changed = self._set_state("error", msg)
        if changed:
            await self._emit_state_changed("error", msg)

    async def handle_message(self, ws: WebSocket, payload: dict[str, Any]) -> None:
        """Dispatch an incoming JSON message from the Chrome extension."""
        if self._ws is not ws:
            return
        msg_type = str(payload.get("type", ""))

        if msg_type in {"hello", "heartbeat", "state_update"}:
            raw_state = str(payload.get("bridge_state", "ready"))
            state: BridgeState = raw_state if raw_state in _VALID_STATES else "error"  # type: ignore[assignment]
            url = str(payload.get("current_url", "") or "")
            ext_ver = payload.get("ext_version")
            if ext_ver:
                self._ext_version = str(ext_ver)
            error = payload.get("error")
            err_str = str(error) if error else None
            if url:
                self._current_url = url
            if msg_type == "hello":
                logger.info(
                    "Chrome extension hello ext_version=%s state=%s url=%s",
                    self._ext_version or "unknown",
                    state,
                    self._current_url,
                )
            changed = self._set_state(state, err_str)
            if changed:
                await self._emit_state_changed(state, err_str)
            return

        if msg_type == "health_result":
            req_id = str(payload.get("request_id", ""))
            fut = self._pending_health.pop(req_id, None)
            raw_state = str(payload.get("bridge_state", "error"))
            state = raw_state if raw_state in _VALID_STATES else "error"  # type: ignore[assignment]
            url = str(payload.get("current_url", "") or "")
            ext_ver = payload.get("ext_version")
            if ext_ver:
                self._ext_version = str(ext_ver)
            err = payload.get("error")
            err_str = str(err) if err else None
            if url:
                self._current_url = url
            changed = self._set_state(state, err_str)
            if changed:
                await self._emit_state_changed(state, err_str)
            if fut is not None and not fut.done():
                fut.set_result((state, url, err_str))
            return

        if msg_type == "prompt_progress":
            logger.debug(
                "Extension prompt progress job=%s elapsed=%sms text_len=%s saw_stop=%s",
                payload.get("job_id"),
                payload.get("elapsed_ms"),
                payload.get("text_len"),
                payload.get("saw_stop"),
            )
            return

        if msg_type == "prompt_result":
            job_id = str(payload.get("job_id", ""))
            fut = self._pending_jobs.pop(job_id, None)
            text = str(payload.get("text", ""))
            url = str(payload.get("current_url", "") or "")
            if url:
                self._current_url = url
            changed = self._set_state("ready", None)
            if changed:
                await self._emit_state_changed("ready", None)
            if fut is not None and not fut.done():
                fut.set_result(text)
            return

        if msg_type == "prompt_error":
            job_id = str(payload.get("job_id", ""))
            fut = self._pending_jobs.pop(job_id, None)
            raw_state = str(payload.get("bridge_state", "error"))
            state = raw_state if raw_state in _VALID_STATES else "error"  # type: ignore[assignment]
            message = str(payload.get("error") or "Extension prompt execution failed.")
            selector = payload.get("selector")
            is_timeout = bool(payload.get("is_timeout", False))
            if is_timeout:
                if fut is not None and not fut.done():
                    fut.set_exception(TimeoutError(message))
                return
            changed = self._set_state(state, message)
            if changed:
                await self._emit_state_changed(state, message)
            if fut is not None and not fut.done():
                fut.set_exception(
                    BrowserUnavailableError(
                        message,
                        bridge_state=state,
                        selector=str(selector) if selector else None,
                    )
                )
            return

        if msg_type == "screenshot_result":
            req_id = str(payload.get("request_id", ""))
            fut = self._pending_screenshots.pop(req_id, None)
            if fut is None or fut.done():
                return
            err = payload.get("error")
            if err:
                fut.set_exception(
                    BrowserUnavailableError(str(err), bridge_state=self._bridge_state)
                )
                return
            raw_b64 = str(payload.get("png_base64", ""))
            if raw_b64.startswith("data:image/png;base64,"):
                raw_b64 = raw_b64.split(",", 1)[1]
            try:
                fut.set_result(base64.b64decode(raw_b64))
            except Exception as exc:
                fut.set_exception(
                    BrowserUnavailableError(
                        f"Invalid screenshot payload from extension: {exc}",
                        bridge_state="error",
                    )
                )
            return

        if msg_type == "reload_result":
            req_id = str(payload.get("request_id", ""))
            fut = self._pending_reloads.pop(req_id, None)
            if fut is not None and not fut.done():
                fut.set_result(payload)

    async def check_health(self) -> BridgeState:
        """Ask the connected Chrome extension to check the target webchat tab."""
        async with self._op_lock:
            if not self.is_connected:
                msg = "Chrome extension is not connected."
                changed = self._set_state("error", msg)
                if changed:
                    await self._emit_state_changed("error", msg)
                return "error"

            self._reload_site_config()
            req_id = uuid.uuid4().hex[:12]
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[tuple[BridgeState, str, str | None]] = loop.create_future()
            self._pending_health[req_id] = fut
            try:
                await self._send_json(
                    {
                        "type": "check_health",
                        "request_id": req_id,
                        "target_site": self.target_site,
                        "site_config": self._site_config,
                    }
                )
                state, _url, _err = await asyncio.wait_for(fut, timeout=10.0)
                return state
            except TimeoutError:
                self._pending_health.pop(req_id, None)
                msg = "Timed out waiting for Chrome extension health check."
                changed = self._set_state("error", msg)
                if changed:
                    await self._emit_state_changed("error", msg)
                return "error"
            except Exception as exc:
                self._pending_health.pop(req_id, None)
                msg = f"Extension health check failed: {exc}"
                changed = self._set_state("error", msg)
                if changed:
                    await self._emit_state_changed("error", msg)
                return "error"

    async def restart(self) -> None:
        """Reload the target tab via the Chrome extension and re-check readiness."""
        async with self._op_lock:
            if not self.is_connected:
                raise BrowserUnavailableError(
                    "Chrome extension is not connected.",
                    bridge_state="error",
                    selector="extension",
                )
            self._reload_site_config()
            req_id = uuid.uuid4().hex[:12]
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[dict[str, Any]] = loop.create_future()
            self._pending_reloads[req_id] = fut
            try:
                await self._send_json(
                    {
                        "type": "reload_tab",
                        "request_id": req_id,
                        "target_site": self.target_site,
                        "site_config": self._site_config,
                    }
                )
                await asyncio.wait_for(fut, timeout=15.0)
            except TimeoutError:
                self._pending_reloads.pop(req_id, None)
            except Exception:
                self._pending_reloads.pop(req_id, None)
        await self.check_health()

    async def switch_target_site(self, target_site: str) -> dict[str, Any]:
        """Switch target site profile and notify the Chrome extension."""
        async with self._op_lock:
            configs = load_site_configs(self.data_dir, self._explicit_sites_path)
            if target_site not in configs or target_site == "template":
                raise ValueError(f"Unknown target site '{target_site}' in sites.json")
            self.target_site = target_site
            self._reload_site_config()
            if self.is_connected:
                await self._send_json(
                    {
                        "type": "switch_site",
                        "target_site": self.target_site,
                        "site_config": self._site_config,
                    }
                )
        if self.is_connected:
            await self.check_health()
        return self.get_state()

    async def send_prompt(
        self,
        prompt: str,
        new_chat: bool = True,
        timeout_s: int = 180,
        stable_s: float = 1.5,
        cancel_check: Callable[[], Awaitable[bool]] | None = None,
    ) -> str:
        """Dispatch a prompt to the Chrome extension and await the completed reply."""
        async with self._op_lock:
            if not self.is_connected:
                raise BrowserUnavailableError(
                    "Chrome extension is not connected.",
                    bridge_state="error",
                    selector="extension",
                )
            self._reload_site_config()
            job_id = f"ext_{uuid.uuid4().hex[:12]}"
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[str] = loop.create_future()
            self._pending_jobs[job_id] = fut

            try:
                await self._send_json(
                    {
                        "type": "run_prompt",
                        "job_id": job_id,
                        "target_site": self.target_site,
                        "site_config": self._site_config,
                        "prompt": prompt,
                        "new_chat": new_chat,
                        "timeout_s": timeout_s,
                        "stable_s": stable_s,
                    }
                )

                deadline = time.monotonic() + float(timeout_s) + 10.0
                while not fut.done():
                    if cancel_check is not None and await cancel_check():
                        with contextlib.suppress(Exception):
                            await self._send_json({"type": "cancel_job", "job_id": job_id})
                        raise asyncio.CancelledError("Prompt execution cancelled.")
                    if time.monotonic() >= deadline:
                        with contextlib.suppress(Exception):
                            await self._send_json({"type": "cancel_job", "job_id": job_id})
                        raise TimeoutError(
                            f"Timed out after {timeout_s}s waiting for extension reply."
                        )
                    await asyncio.sleep(0.1)

                return await fut
            finally:
                self._pending_jobs.pop(job_id, None)

    async def screenshot(self) -> bytes:
        """Request a visible-tab PNG screenshot from the Chrome extension."""
        async with self._op_lock:
            if not self.is_connected:
                raise BrowserUnavailableError(
                    "Chrome extension is not connected.",
                    bridge_state="error",
                    selector="extension",
                )
            req_id = uuid.uuid4().hex[:12]
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[bytes] = loop.create_future()
            self._pending_screenshots[req_id] = fut
            try:
                await self._send_json(
                    {
                        "type": "screenshot",
                        "request_id": req_id,
                        "target_site": self.target_site,
                        "site_config": self._site_config,
                    }
                )
                return await asyncio.wait_for(fut, timeout=10.0)
            except TimeoutError as exc:
                self._pending_screenshots.pop(req_id, None)
                raise BrowserUnavailableError(
                    "Timed out waiting for extension screenshot.",
                    bridge_state=self._bridge_state,
                ) from exc
            finally:
                self._pending_screenshots.pop(req_id, None)
