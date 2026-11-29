"""Playwright browser driver with self-healing fallback selectors and state detection."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from playwright.async_api import BrowserContext, Locator, Page, Playwright, async_playwright

from app.models import BridgeState

try:
    from app.storage.redaction import redact_secrets
except ImportError:  # pragma: no cover

    def redact_secrets(text: str | None) -> str:
        return text or ""


logger = logging.getLogger(__name__)

_BUNDLED_SITES_PATH = Path(__file__).resolve().parent / "sites.json"


class BrowserUnavailableError(RuntimeError):
    """Raised when the browser session is unavailable, challenged, or selectors fail."""

    def __init__(
        self,
        message: str,
        bridge_state: BridgeState = "error",
        selector: str | None = None,
    ) -> None:
        super().__init__(message)
        self.bridge_state: BridgeState = bridge_state
        self.selector: str | None = selector


def load_site_configs(data_dir: Path, sites_path: Path | None = None) -> dict[str, Any]:
    """Load selector configs from <DATA_DIR>/sites.json or bundled sites.json."""
    candidates: list[Path] = []
    if sites_path is not None:
        candidates.append(sites_path)
    candidates.append(data_dir / "sites.json")
    candidates.append(_BUNDLED_SITES_PATH)

    for path in candidates:
        if path.is_file():
            with path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return data
    raise FileNotFoundError("No valid sites.json configuration found.")


class WebChatDriver:
    """Controls a persistent Chromium Playwright context to automate a webchat UI."""

    def __init__(
        self,
        settings: Any = None,
        *,
        data_dir: Path | str | None = None,
        headless: bool | None = None,
        mock_mode: bool | None = None,
        mock_site_url: str | None = None,
        target_site: str | None = None,
        event_bus: Any = None,
        sites_path: Path | str | None = None,
    ) -> None:
        self.settings = settings
        raw_data_dir = data_dir or getattr(settings, "DATA_DIR", Path("/data"))
        self.data_dir = Path(raw_data_dir)
        self.profile_dir = self.data_dir / "profile"
        self.debug_dir = self.data_dir / "debug"

        self.headless: bool = (
            headless
            if headless is not None
            else bool(getattr(settings, "HEADLESS", False))
        )
        self.mock_mode: bool = (
            mock_mode
            if mock_mode is not None
            else bool(getattr(settings, "MOCK_MODE", False))
        )
        self.mock_site_url: str = str(
            mock_site_url or getattr(settings, "MOCK_SITE_URL", "http://127.0.0.1:8099")
        )
        configured_site = target_site or str(getattr(settings, "TARGET_SITE", "chatgpt"))
        self.target_site: str = "mock" if self.mock_mode else configured_site
        self.event_bus = event_bus
        self._explicit_sites_path = Path(sites_path) if sites_path is not None else None

        self._site_config: dict[str, Any] = {}
        self.target_url: str = ""
        self._reload_site_config()

        self._playwright: Playwright | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._bridge_state: BridgeState = "starting"
        self._last_error: str | None = None
        self._op_lock = asyncio.Lock()

    def list_available_sites(self) -> list[str]:
        """Return configured site names from sites.json (excluding template)."""
        configs = load_site_configs(self.data_dir, self._explicit_sites_path)
        return sorted(name for name in configs if name != "template")

    async def switch_target_site(self, target_site: str) -> dict[str, Any]:
        """Switch active site profile, reload selectors, and navigate if running."""
        async with self._op_lock:
            configs = load_site_configs(self.data_dir, self._explicit_sites_path)
            if target_site not in configs or target_site == "template":
                raise ValueError(f"Unknown target site '{target_site}' in sites.json")

            prev_site = self.target_site
            self.target_site = target_site
            self._reload_site_config()

            if self._browser_alive() and self._page is not None and self.target_url:
                try:
                    await self._page.goto(
                        self.target_url, wait_until="domcontentloaded", timeout=30000
                    )
                except Exception as exc:
                    msg = f"Failed to navigate to {self.target_url}: {exc}"
                    logger.warning(msg)
                    self._set_state("error", msg)
                    await self._emit_state_changed("error", msg)
                    return self.get_state()
                await self._check_health_unlocked()
            elif prev_site != target_site:
                await self._emit_state_changed(
                    self._bridge_state, f"Switched target site to {target_site}"
                )
            return self.get_state()

    def _reload_site_config(self) -> None:
        configs = load_site_configs(self.data_dir, self._explicit_sites_path)
        if self.target_site not in configs:
            raise ValueError(f"Unknown target site '{self.target_site}' in sites.json")
        self._site_config = dict(configs[self.target_site])
        url = str(self._site_config.get("url", ""))
        if self.target_site == "mock" and self.mock_site_url:
            url = self.mock_site_url
        self.target_url = url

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

    def _browser_alive(self) -> bool:
        if self._context is None or self._page is None:
            return False
        try:
            if hasattr(self._context, "is_closed") and self._context.is_closed():
                return False
        except Exception:
            pass
        try:
            return not self._page.is_closed()
        except Exception:
            return False

    def get_state(self) -> dict[str, Any]:
        """Return current driver state snapshot, checking live browser status."""
        alive = self._browser_alive()
        current_url = ""
        bridge_state: BridgeState = self._bridge_state
        last_error = self._last_error

        if alive and self._page is not None:
            try:
                current_url = self._page.url
            except Exception:
                current_url = ""
        elif bridge_state == "ready":
            bridge_state = "error"
            last_error = last_error or "Browser context is not running."

        return {
            "bridge_state": bridge_state,
            "browser_alive": alive,
            "last_error": last_error,
            "target_site": self.target_site,
            "current_url": current_url,
        }

    async def start(self) -> None:
        """Start Playwright persistent Chromium context and navigate to target site."""
        async with self._op_lock:
            await self._start_unlocked()

    async def _start_unlocked(self) -> None:
        try:
            self.profile_dir.mkdir(parents=True, exist_ok=True)
            self.debug_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            msg = f"Failed to initialize browser data directories: {exc}"
            logger.error(msg)
            changed = self._set_state("error", msg)
            if changed:
                await self._emit_state_changed("error", msg)
            raise BrowserUnavailableError(msg, bridge_state="error") from exc

        self._reload_site_config()

        try:
            if self._playwright is None:
                self._playwright = await async_playwright().start()

            self._context = await self._playwright.chromium.launch_persistent_context(
                user_data_dir=str(self.profile_dir),
                headless=self.headless,
                viewport={"width": 1280, "height": 800},
            )
            self._page = (
                self._context.pages[0]
                if self._context.pages
                else await self._context.new_page()
            )
        except Exception as exc:
            msg = f"Failed to launch Playwright browser: {exc}"
            logger.exception(msg)
            await self._stop_unlocked()
            changed = self._set_state("error", msg)
            if changed:
                await self._emit_state_changed("error", msg)
            return

        self._set_state("starting", None)

        if self.target_url:
            try:
                await self._page.goto(self.target_url, wait_until="domcontentloaded", timeout=30000)
            except Exception as exc:
                msg = f"Failed to navigate to {self.target_url}: {exc}"
                logger.warning(msg)
                changed = self._set_state("error", msg)
                if changed:
                    await self._emit_state_changed("error", msg)
                return

        await self._check_health_unlocked()

    async def stop(self) -> None:
        """Close Playwright context and stop Playwright cleanly."""
        async with self._op_lock:
            await self._stop_unlocked()

    async def _stop_unlocked(self) -> None:
        if self._context is not None:
            try:
                await self._context.close()
            except Exception:
                logger.debug("Error closing browser context", exc_info=True)
            self._context = None
        self._page = None
        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception:
                logger.debug("Error stopping Playwright", exc_info=True)
            self._playwright = None

    async def restart(self) -> None:
        """Stop and restart the persistent browser context."""
        async with self._op_lock:
            await self._stop_unlocked()
            await self._start_unlocked()

    def _selectors_for(self, role: str) -> list[str]:
        val = self._site_config.get(role, [])
        if isinstance(val, str):
            return [val]
        if isinstance(val, list):
            return [str(item) for item in val if item]
        return []

    async def _save_debug_screenshot(self, prefix: str = "fail") -> Path | None:
        if not self._browser_alive() or self._page is None:
            return None
        ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%S_%f")
        out_path = self.debug_dir / f"{prefix}_{ts}.png"
        try:
            self.debug_dir.mkdir(parents=True, exist_ok=True)
            await self._page.screenshot(path=str(out_path), type="png")
            return out_path
        except Exception:
            logger.warning("Failed to capture debug screenshot", exc_info=True)
            return None

    async def _find_visible_locator(
        self,
        role: str,
        timeout_ms: int = 3000,
    ) -> Locator | None:
        """Return the first visible locator matching any fallback selector for role."""
        if self._page is None:
            return None
        selectors = self._selectors_for(role)
        if not selectors:
            return None

        deadline = time.monotonic() + (timeout_ms / 1000.0)
        while True:
            for selector in selectors:
                loc = self._page.locator(selector).first
                try:
                    if await loc.is_visible():
                        return loc
                except Exception:
                    continue
            if time.monotonic() >= deadline:
                return None
            await asyncio.sleep(0.08)

    async def _require_locator(self, role: str, timeout_ms: int = 5000) -> Locator:
        """Resolve a required selector role or capture screenshot + raise error."""
        selectors = self._selectors_for(role)
        loc = await self._find_visible_locator(role, timeout_ms=timeout_ms)
        if loc is not None:
            return loc

        # Before blaming missing selector, check if a challenge/logout state caused it
        await self._assert_no_blocking_state()

        await self._save_debug_screenshot("fail")
        msg = f"Selector role '{role}' matched no visible element. Tried candidates: {selectors}"
        changed = self._set_state("error", msg)
        if changed:
            await self._emit_state_changed("error", msg)
        raise BrowserUnavailableError(msg, bridge_state="error", selector=role)

    async def _detect_blocking_state(self) -> tuple[BridgeState, str, str] | None:
        """Inspect page for captcha, logged-out, rate-limit, or error indicators."""
        if not self._browser_alive() or self._page is None:
            return ("error", "page", "Browser page is not initialized.")

        checks: list[tuple[BridgeState, str, str]] = [
            ("captcha", "captcha_indicator", "CAPTCHA or human verification challenge detected."),
            ("logged_out", "logged_out_indicator", "Webchat session is logged out."),
            ("rate_limited", "rate_limit_indicator", "Webchat rate limit indicator detected."),
            ("error", "error_indicator", "Webchat error banner detected."),
        ]
        for state, role, desc in checks:
            for selector in self._selectors_for(role):
                try:
                    loc = self._page.locator(selector).first
                    if await loc.is_visible():
                        return (state, role, f"{desc} (matched {selector})")
                except Exception:
                    continue
        return None

    async def _assert_no_blocking_state(self) -> None:
        """Raise BrowserUnavailableError if any blocking indicator is visible."""
        if not self._browser_alive() or self._page is None or self._page.is_closed():
            msg = "Browser page closed unexpectedly."
            changed = self._set_state("error", msg)
            if changed:
                await self._emit_state_changed("error", msg)
            raise BrowserUnavailableError(msg, bridge_state="error", selector="browser")

        detected = await self._detect_blocking_state()
        if detected is None:
            return
        state, role, message = detected
        changed = self._set_state(state, message)
        if changed:
            await self._emit_state_changed(state, message)
        await self._save_debug_screenshot("fail")
        raise BrowserUnavailableError(message, bridge_state=state, selector=role)

    async def check_health(self) -> BridgeState:
        """Evaluate current browser and webchat page readiness."""
        async with self._op_lock:
            return await self._check_health_unlocked()

    async def _check_health_unlocked(self) -> BridgeState:
        if not self._browser_alive() or self._page is None:
            changed = self._set_state("error", "Browser context is not running.")
            if changed:
                await self._emit_state_changed("error", "Browser context is not running.")
            return "error"

        detected = await self._detect_blocking_state()
        if detected is not None:
            state, _role, message = detected
            changed = self._set_state(state, message)
            if changed:
                await self._emit_state_changed(state, message)
            return state

        prompt_loc = await self._find_visible_locator("prompt_input", timeout_ms=1500)
        if prompt_loc is not None:
            changed = self._set_state("ready", None)
            if changed:
                await self._emit_state_changed("ready", "Prompt input ready.")
            return "ready"

        msg = "Prompt input is not visible on page."
        changed = self._set_state("error", msg)
        if changed:
            await self._emit_state_changed("error", msg)
        return "error"

    async def _is_stop_visible(self) -> bool:
        if self._page is None or self._page.is_closed():
            return False
        for selector in self._selectors_for("stop_button"):
            try:
                if await self._page.locator(selector).first.is_visible():
                    return True
            except Exception:
                continue
        return False

    async def _click_stop_if_visible(self) -> None:
        if self._page is None or self._page.is_closed():
            return
        for selector in self._selectors_for("stop_button"):
            try:
                loc = self._page.locator(selector).first
                if await loc.is_visible():
                    await loc.click(timeout=1000)
                    return
            except Exception:
                continue

    async def _count_assistant_messages(self) -> tuple[int, str | None]:
        """Return (message_count, matching_selector) for assistant_message role."""
        if self._page is None or self._page.is_closed():
            return 0, None
        for selector in self._selectors_for("assistant_message"):
            try:
                loc = self._page.locator(selector)
                count = await loc.count()
                if count > 0:
                    return count, selector
            except Exception:
                continue
        return 0, None

    async def _latest_assistant_text(
        self, preferred_selector: str | None = None
    ) -> tuple[int, str]:
        """Return (count, text_of_last_assistant_message)."""
        if self._page is None or self._page.is_closed():
            return 0, ""
        selectors = self._selectors_for("assistant_message")
        if preferred_selector and preferred_selector in selectors:
            selectors = [preferred_selector] + [s for s in selectors if s != preferred_selector]

        for selector in selectors:
            try:
                loc = self._page.locator(selector)
                count = await loc.count()
                if count > 0:
                    last = loc.nth(count - 1)
                    text = await last.text_content()
                    if text is None:
                        text = await last.inner_text()
                    return count, text.strip()
            except Exception:
                continue
        return 0, ""

    async def _prepare_conversation(self, new_chat: bool) -> None:
        """Navigate or start a new chat when requested, waiting for DOM reset."""
        if self._page is None or self._page.is_closed():
            raise BrowserUnavailableError("Browser is not started.", bridge_state="error")

        current_url = self._page.url or ""
        on_target = bool(self.target_url) and current_url.startswith(self.target_url.rstrip("/"))
        if not on_target and self.target_url:
            await self._page.goto(self.target_url, wait_until="domcontentloaded", timeout=30000)
            return

        if new_chat:
            new_btn = await self._find_visible_locator("new_chat_button", timeout_ms=1500)
            if new_btn is not None:
                await new_btn.click()
                clear_deadline = time.monotonic() + 3.0
                while time.monotonic() < clear_deadline:
                    count, _ = await self._count_assistant_messages()
                    if count == 0:
                        break
                    await asyncio.sleep(0.05)
            elif self.target_url:
                await self._page.goto(self.target_url, wait_until="domcontentloaded", timeout=30000)

    async def _insert_prompt(self, prompt_loc: Locator, prompt: str) -> None:
        """Insert full prompt quickly via fill() or DOM input event (never type char-by-char)."""
        try:
            await prompt_loc.fill(prompt)
            return
        except Exception:
            pass

        await prompt_loc.evaluate(
            """(el, value) => {
                el.focus();
                if ('value' in el && typeof el.value === 'string') {
                    el.value = value;
                } else {
                    el.textContent = value;
                    if (el.classList) {
                        el.classList.remove('ql-blank');
                    }
                }
                el.dispatchEvent(new InputEvent('input', { bubbles: true, data: value }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
            }""",
            prompt,
        )

    async def send_prompt(
        self,
        prompt: str,
        new_chat: bool = True,
        timeout_s: int = 180,
        stable_s: float = 1.5,
        cancel_check: Callable[[], Awaitable[bool]] | None = None,
    ) -> str:
        """Send a prompt to the webchat UI and wait until the reply finishes streaming."""
        async with self._op_lock:
            return await self._send_prompt_unlocked(
                prompt=prompt,
                new_chat=new_chat,
                timeout_s=timeout_s,
                stable_s=stable_s,
                cancel_check=cancel_check,
            )

    async def _send_prompt_unlocked(
        self,
        *,
        prompt: str,
        new_chat: bool,
        timeout_s: int,
        stable_s: float,
        cancel_check: Callable[[], Awaitable[bool]] | None,
    ) -> str:
        if not self._browser_alive() or self._page is None:
            raise BrowserUnavailableError(
                "Browser is not running.", bridge_state="error", selector="browser"
            )

        await self._prepare_conversation(new_chat=new_chat)
        await self._assert_no_blocking_state()

        prompt_loc = await self._require_locator("prompt_input", timeout_ms=5000)
        prev_count, preferred_sel = await self._count_assistant_messages()
        await self._insert_prompt(prompt_loc, prompt)
        send_loc = await self._require_locator("send_button", timeout_ms=5000)
        await send_loc.click()

        deadline = time.monotonic() + float(timeout_s)
        saw_stop = False
        saw_new_message = False
        last_text = ""
        last_change_at = time.monotonic()

        while True:
            if cancel_check is not None and await cancel_check():
                await self._click_stop_if_visible()
                raise asyncio.CancelledError("Prompt execution cancelled.")

            if not self._browser_alive() or self._page is None or self._page.is_closed():
                msg = "Browser page closed unexpectedly while waiting for reply."
                changed = self._set_state("error", msg)
                if changed:
                    await self._emit_state_changed("error", msg)
                raise BrowserUnavailableError(msg, bridge_state="error", selector="browser")

            await self._assert_no_blocking_state()

            if time.monotonic() >= deadline:
                await self._click_stop_if_visible()
                await self._save_debug_screenshot("fail")
                raise TimeoutError(f"Timed out after {timeout_s}s waiting for webchat reply.")

            stop_visible = await self._is_stop_visible()
            if stop_visible:
                saw_stop = True

            count, current_text = await self._latest_assistant_text(preferred_sel)
            if count > prev_count:
                saw_new_message = True

            now = time.monotonic()
            if current_text != last_text:
                last_text = current_text
                last_change_at = now

            has_nonempty_reply = saw_new_message and current_text != ""
            finished_empty_gen = saw_stop and not stop_visible
            if (
                not stop_visible
                and (has_nonempty_reply or finished_empty_gen)
                and (now - last_change_at) >= stable_s
            ):
                changed = self._set_state("ready", None)
                if changed:
                    await self._emit_state_changed("ready", None)
                return current_text

            await asyncio.sleep(0.1)

    async def screenshot(self) -> bytes:
        """Capture and return a PNG screenshot of the current browser page."""
        async with self._op_lock:
            if not self._browser_alive() or self._page is None:
                raise BrowserUnavailableError(
                    "Browser page is not available for screenshot.",
                    bridge_state=self._bridge_state,
                )
            return await self._page.screenshot(type="png")
