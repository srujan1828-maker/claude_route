"""FastAPI application entrypoint, middleware, and lifecycle management for WebChat Bridge."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from limits import RateLimitItem
from limits import parse as parse_rate_limit
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api import admin, events, extension, messages
from app.auth import AnthropicHTTPException, KeyManager, anthropic_error, extract_api_key
from app.config import RuntimeConfigManager, Settings, validate_production_secrets

try:
    from app.storage.redaction import redact_secrets
except ImportError:  # pragma: no cover
    def redact_secrets(text: str | None) -> str:
        return text or ""


class _SecretRedactFilter(logging.Filter):
    """Filter ensuring logged messages never expose raw API keys or auth headers."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_secrets(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    redact_secrets(a) if isinstance(a, str) else a for a in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: redact_secrets(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
        return True


class JsonLogFormatter(logging.Formatter):
    """Structured single-line JSON log formatter with secret redaction."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_secrets(record.getMessage()),
        }
        if record.exc_info:
            payload["exc_info"] = redact_secrets(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


def _apply_logger_config(
    target_logger: logging.Logger,
    level: int,
    *,
    propagate: bool,
) -> None:
    target_logger.setLevel(level)
    target_logger.propagate = propagate
    kept = [h for h in target_logger.handlers if "LogCaptureHandler" in type(h).__name__]
    target_logger.handlers = kept
    handler = logging.StreamHandler()
    handler.setFormatter(JsonLogFormatter())
    handler.addFilter(_SecretRedactFilter())
    target_logger.addHandler(handler)


def configure_logging(level: int = logging.INFO) -> None:
    """Configure structured JSON logging with secret redaction across root and uvicorn."""
    _apply_logger_config(logging.getLogger(), level, propagate=True)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        _apply_logger_config(logging.getLogger(name), level, propagate=False)


logger = logging.getLogger(__name__)


class _PayloadTooLargeError(Exception):
    pass


class MaxBodySizeMiddleware:
    """ASGI middleware rejecting request bodies larger than max_bytes with 413."""

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self.max_bytes <= 0:
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", []))
        content_length_raw = headers.get(b"content-length")
        if content_length_raw is not None:
            try:
                content_length = int(content_length_raw.decode("latin-1"))
            except ValueError:
                content_length = 0
            if content_length > self.max_bytes:
                resp = anthropic_error(
                    413,
                    "request_too_large",
                    f"Request body exceeds limit of {self.max_bytes} bytes",
                )
                await resp(scope, receive, send)
                return

        total_bytes = 0
        response_started = False

        async def limited_receive() -> Message:
            nonlocal total_bytes
            message = await receive()
            if message["type"] == "http.request":
                total_bytes += len(message.get("body", b""))
                if total_bytes > self.max_bytes:
                    scope["_body_too_large"] = True
                    scope["_max_body_bytes"] = self.max_bytes
                    raise _PayloadTooLargeError()
            return message

        async def tracked_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except _PayloadTooLargeError:
            if not response_started:
                resp = anthropic_error(
                    413,
                    "request_too_large",
                    f"Request body exceeds limit of {self.max_bytes} bytes",
                )
                await resp(scope, receive, send)


def _is_cors_scoped_path(path: str) -> bool:
    return path == "/healthz" or path == "/readyz" or path == "/admin" or path.startswith("/admin/")


class ScopedCORSMiddleware:
    """Pure ASGI CORS middleware applied strictly to /admin/*, /healthz, and /readyz."""

    _ALLOWED_METHODS = "GET, POST, PUT, DELETE, OPTIONS"
    _ALLOWED_HEADERS = "x-api-key, authorization, content-type"

    def __init__(self, app: ASGIApp, allowed_origin: str) -> None:
        self.app = app
        self.allowed_origin = allowed_origin.rstrip("/")

    def _origin_allowed(self, origin: str | None) -> bool:
        if not origin or not self.allowed_origin:
            return False
        return origin.rstrip("/") == self.allowed_origin

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if not _is_cors_scoped_path(path):
            await self.app(scope, receive, send)
            return

        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers", [])
        }
        origin = headers.get("origin")
        method = scope.get("method", "GET").upper()
        origin_ok = self._origin_allowed(origin)

        if method == "OPTIONS" and "access-control-request-method" in headers:
            if not origin_ok:
                await send(
                    {
                        "type": "http.response.start",
                        "status": 403,
                        "headers": [(b"content-type", b"text/plain"), (b"vary", b"Origin")],
                    }
                )
                await send({"type": "http.response.body", "body": b"Disallowed CORS origin"})
                return

            resp_headers = [
                (b"access-control-allow-origin", origin.encode("latin-1")),  # type: ignore[union-attr]
                (b"access-control-allow-methods", self._ALLOWED_METHODS.encode("latin-1")),
                (b"access-control-allow-headers", self._ALLOWED_HEADERS.encode("latin-1")),
                (b"access-control-max-age", b"600"),
                (b"vary", b"Origin"),
            ]
            await send({"type": "http.response.start", "status": 204, "headers": resp_headers})
            await send({"type": "http.response.body", "body": b""})
            return

        async def send_with_cors(message: Message) -> None:
            if message["type"] == "http.response.start" and origin_ok and origin is not None:
                raw_headers = list(message.get("headers", []))
                raw_headers.append((b"access-control-allow-origin", origin.encode("latin-1")))
                raw_headers.append((b"vary", b"Origin"))
                message = {**message, "headers": raw_headers}
            await send(message)

        await self.app(scope, receive, send_with_cors)


def _rate_limit_key(request: Request) -> str:
    api_key = extract_api_key(request)
    key_manager: KeyManager | None = getattr(request.app.state, "key_manager", None)
    if api_key and key_manager is not None and (
        key_manager.verify_agent_key(api_key) == "ok"
        or key_manager.verify_admin_key(api_key) == "ok"
    ):
        digest = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]
        return f"key:{digest}"
    return f"ip:{get_remote_address(request)}"


def _make_rate_limit_dependency(
    scope_name: str,
    limit_str: str,
) -> Callable[[Request], Awaitable[None]]:
    parsed: RateLimitItem = parse_rate_limit(limit_str)

    async def _check_rate_limit(request: Request) -> None:
        limiter: Limiter | None = getattr(request.app.state, "limiter", None)
        if limiter is None or not getattr(limiter, "enabled", True):
            return
        key = f"{scope_name}:{_rate_limit_key(request)}"
        if not limiter._limiter.hit(parsed, key):
            raise AnthropicHTTPException(
                429,
                "rate_limit_error",
                "Rate limit exceeded. Please retry later.",
            )

    return _check_rate_limit


def _status_to_error_type(status_code: int) -> str:
    mapping = {
        400: "invalid_request_error",
        401: "authentication_error",
        403: "permission_error",
        404: "not_found_error",
        413: "request_too_large",
        429: "rate_limit_error",
        529: "overloaded_error",
    }
    return mapping.get(status_code, "api_error")


def _build_lifespan(settings: Settings):
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        validate_production_secrets(settings)
        settings.DATA_DIR.mkdir(parents=True, exist_ok=True)
        app.state.started_at = time.monotonic()

        event_bus: events.EventBus = app.state.event_bus
        runtime_config: RuntimeConfigManager = app.state.runtime_config

        log_path = settings.DATA_DIR / "bridge_log.jsonl"
        if getattr(app.state, "log_store", None) is None:
            from app.storage.logstore import LogStore

            app.state.log_store = LogStore(log_path=log_path)

        owns_storage = False
        if getattr(app.state, "storage_backend", None) is None:
            from app.storage.drive import create_storage_backend

            app.state.storage_backend = create_storage_backend(
                settings,
                log_path,
                event_bus=event_bus,
                file_lock=getattr(app.state.log_store, "file_lock", None),
            )
            owns_storage = True

        if hasattr(app.state.log_store, "set_storage_backend"):
            app.state.log_store.set_storage_backend(app.state.storage_backend)

        owns_driver = False
        if getattr(app.state, "driver", None) is None:
            if settings.DRIVER_MODE == "extension" and not settings.MOCK_MODE:
                from app.bridge.extension_driver import ExtensionBridgeDriver

                app.state.driver = ExtensionBridgeDriver(
                    settings=settings,
                    data_dir=settings.DATA_DIR,
                    target_site=runtime_config.get().target_site,
                    event_bus=event_bus,
                )
            else:
                from app.bridge.webchat import WebChatDriver

                app.state.driver = WebChatDriver(
                    settings=settings,
                    data_dir=settings.DATA_DIR,
                    target_site=runtime_config.get().target_site,
                    event_bus=event_bus,
                )
            owns_driver = True

        owns_job_manager = False
        if getattr(app.state, "provider_manager", None) is None:
            from app.providers.store import ProviderManager

            app.state.provider_manager = ProviderManager(data_dir=settings.DATA_DIR)

        if getattr(app.state, "obsidian_brain", None) is None:
            from app.obsidian import ObsidianBrain

            vault_cfg = runtime_config.get().obsidian_vault_path.strip()
            vault_dir = vault_cfg or str(settings.DATA_DIR / "obsidian_brain")
            app.state.obsidian_brain = ObsidianBrain(vault_dir)

        if getattr(app.state, "job_manager", None) is None:
            from app.jobs import JobManager

            app.state.job_manager = JobManager(
                driver=app.state.driver,
                log_store=app.state.log_store,
                runtime_config=runtime_config,
                event_bus=event_bus,
                max_queue_size=settings.QUEUE_MAX_SIZE,
                provider_manager=app.state.provider_manager,
                obsidian_brain=app.state.obsidian_brain,
            )
            owns_job_manager = True

        if owns_driver:
            await app.state.driver.start()
        if owns_job_manager:
            await app.state.job_manager.start()

        try:
            yield
        finally:
            if owns_job_manager:
                await app.state.job_manager.stop()
            if owns_storage:
                await app.state.storage_backend.shutdown()
            if owns_driver:
                await app.state.driver.stop()

    return lifespan


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI WebChat Bridge application."""
    configure_logging()

    cfg = settings or Settings()
    app = FastAPI(
        title="WebChat Bridge",
        version=cfg.VERSION,
        lifespan=_build_lifespan(cfg),
    )

    app.state.settings = cfg
    app.state.started_at = time.monotonic()
    app.state.key_manager = KeyManager(
        initial_agent_key=cfg.AGENT_API_KEY,
        admin_key=cfg.ADMIN_API_KEY,
        data_dir=cfg.DATA_DIR,
    )
    app.state.runtime_config = RuntimeConfigManager(
        settings=cfg,
        persist_path=cfg.DATA_DIR / "runtime_config.json",
    )
    app.state.event_bus = events.EventBus()
    app.state.limiter = Limiter(key_func=_rate_limit_key)

    @app.exception_handler(AnthropicHTTPException)
    async def _anthropic_http_exc_handler(
        request: Request,
        exc: AnthropicHTTPException,
    ) -> JSONResponse:
        return anthropic_error(exc.status_code, exc.error_type, exc.error_message)

    @app.exception_handler(RateLimitExceeded)
    async def _rate_limit_exc_handler(
        request: Request,
        exc: RateLimitExceeded,
    ) -> JSONResponse:
        return anthropic_error(429, "rate_limit_error", "Rate limit exceeded. Please retry later.")

    @app.exception_handler(StarletteHTTPException)
    async def _http_exc_handler(
        request: Request,
        exc: StarletteHTTPException,
    ) -> JSONResponse:
        if request.scope.get("_body_too_large"):
            limit = request.scope.get("_max_body_bytes", cfg.MAX_BODY_BYTES)
            return anthropic_error(
                413,
                "request_too_large",
                f"Request body exceeds limit of {limit} bytes",
            )
        if isinstance(exc, AnthropicHTTPException):
            return anthropic_error(exc.status_code, exc.error_type, exc.error_message)
        message = str(exc.detail) if exc.detail else "HTTP error"
        return anthropic_error(exc.status_code, _status_to_error_type(exc.status_code), message)

    @app.exception_handler(RequestValidationError)
    async def _validation_exc_handler(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        if request.scope.get("_body_too_large"):
            limit = request.scope.get("_max_body_bytes", cfg.MAX_BODY_BYTES)
            return anthropic_error(
                413,
                "request_too_large",
                f"Request body exceeds limit of {limit} bytes",
            )
        status_code = 400 if request.url.path.startswith("/v1") else 422
        details = "; ".join(
            f"{'.'.join(str(p) for p in err.get('loc', ()))}: {err.get('msg', 'invalid')}"
            for err in exc.errors()[:5]
        )
        logger.warning("Validation error on %s (%s): %s", request.url.path, status_code, details)
        return anthropic_error(status_code, "invalid_request_error", details or "Invalid request")

    @app.exception_handler(Exception)
    async def _unhandled_exc_handler(request: Request, exc: Exception) -> JSONResponse:
        if request.scope.get("_body_too_large"):
            limit = request.scope.get("_max_body_bytes", cfg.MAX_BODY_BYTES)
            return anthropic_error(
                413,
                "request_too_large",
                f"Request body exceeds limit of {limit} bytes",
            )
        logger.exception("Unhandled application error on %s", request.url.path)
        return anthropic_error(500, "api_error", "Internal server error")

    @app.get("/healthz", tags=["health"])
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "version": cfg.VERSION}

    @app.get("/readyz", tags=["health"])
    async def readyz(request: Request) -> JSONResponse:
        driver = getattr(request.app.state, "driver", None)
        job_manager = getattr(request.app.state, "job_manager", None)
        if driver is None or job_manager is None:
            return JSONResponse(
                status_code=503,
                content={
                    "status": "not_ready",
                    "bridge_state": "starting",
                    "browser_alive": False,
                    "paused": False,
                },
            )
        driver_state = driver.get_state()
        jm_status = job_manager.status()
        bridge_state = driver_state.get("bridge_state", "error")
        browser_alive = bool(driver_state.get("browser_alive", False))
        paused = bool(jm_status.get("paused", False))
        provider_manager = getattr(request.app.state, "provider_manager", None)
        has_api_ready = False
        if provider_manager is not None:
            has_api_ready = any(
                c.kind != "webchat" for c in provider_manager.get_ordered_candidates()
            )
        if not paused and ((bridge_state == "ready" and browser_alive) or has_api_ready):
            effective_state = (
                "ready" if (has_api_ready and bridge_state != "ready") else bridge_state
            )
            return JSONResponse(
                status_code=200,
                content={
                    "status": "ready",
                    "bridge_state": effective_state,
                    "browser_alive": browser_alive,
                    "paused": False,
                },
            )
        return JSONResponse(
            status_code=503,
            content={
                "status": "not_ready",
                "bridge_state": bridge_state,
                "browser_alive": browser_alive,
                "paused": paused,
            },
        )

    agent_rate_dep = _make_rate_limit_dependency("agent", cfg.RATE_LIMIT_AGENT)
    admin_rate_dep = _make_rate_limit_dependency("admin", cfg.RATE_LIMIT_ADMIN)

    app.include_router(messages.router, dependencies=[Depends(agent_rate_dep)])
    app.include_router(admin.router, dependencies=[Depends(admin_rate_dep)])
    app.include_router(events.router, dependencies=[Depends(admin_rate_dep)])
    app.include_router(extension.router)

    app.add_middleware(MaxBodySizeMiddleware, max_bytes=cfg.MAX_BODY_BYTES)
    app.add_middleware(ScopedCORSMiddleware, allowed_origin=cfg.FRONTEND_ORIGIN)

    return app


def _should_build_default_app() -> bool:
    """Avoid crashing at import time if production env vars are not yet populated in tests."""
    return os.environ.get("WEBCHAT_SKIP_DEFAULT_APP") != "1"


app = create_app() if _should_build_default_app() else None  # type: ignore[assignment]
