"""Admin API endpoints for WebChat Bridge."""

from __future__ import annotations

import inspect
import logging
import time
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse

from app.auth import AnthropicHTTPException, KeyManager, require_admin_key
from app.bridge.webchat import BrowserUnavailableError, load_site_configs
from app.config import RuntimeConfigManager, Settings
from app.models import AdminStatusResponse, LogRecord, RuntimeConfig, RuntimeConfigPatch

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    dependencies=[Depends(require_admin_key)],
)


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _get_state(request: Request, attr: str) -> Any:
    obj = getattr(request.app.state, attr, None)
    if obj is None:
        raise AnthropicHTTPException(500, "api_error", f"Component '{attr}' is not initialized")
    return obj


@router.get("/status", response_model=AdminStatusResponse)
async def get_status(request: Request) -> AdminStatusResponse:
    """Return overall bridge, browser, queue, and storage sync status."""
    settings: Settings = _get_state(request, "settings")
    driver = _get_state(request, "driver")
    job_manager = _get_state(request, "job_manager")
    storage_backend = _get_state(request, "storage_backend")
    started_at = float(getattr(request.app.state, "started_at", time.monotonic()))

    driver_state = driver.get_state()
    jm_status = job_manager.status()
    sync_status = storage_backend.status()
    uptime = max(0.0, round(time.monotonic() - started_at, 2))

    return AdminStatusResponse(
        bridge_state=driver_state["bridge_state"],
        paused=bool(jm_status.get("paused", False)),
        queue_length=int(jm_status.get("queue_length", 0)),
        current_job=jm_status.get("current_job"),
        uptime_seconds=uptime,
        browser_alive=bool(driver_state.get("browser_alive", False)),
        last_successful_reply_at=jm_status.get("last_successful_reply_at"),
        last_error=driver_state.get("last_error"),
        drive_sync=sync_status,
        version=settings.VERSION,
        mock_mode=settings.MOCK_MODE,
        target_site=driver_state.get("target_site"),
        ext_version=driver_state.get("ext_version"),
    )


@router.get("/requests")
async def list_requests(
    request: Request,
    limit: int = Query(default=50, ge=1, le=500),
    cursor: str | None = Query(default=None),
    status: str | None = Query(default=None),
    q: str | None = Query(default=None),
) -> dict[str, Any]:
    """Query paginated request log records."""
    log_store = _get_state(request, "log_store")
    return log_store.query(limit=limit, cursor=cursor, status=status, q=q)


@router.get("/requests/{record_id}", response_model=LogRecord)
async def get_request_record(request: Request, record_id: str) -> LogRecord:
    """Retrieve a single request log record by ID."""
    log_store = _get_state(request, "log_store")
    record = log_store.get(record_id)
    if record is None:
        raise AnthropicHTTPException(404, "not_found_error", f"Request '{record_id}' not found")
    return record


@router.get("/stats")
async def get_stats(request: Request) -> dict[str, Any]:
    """Return aggregated request counts, latencies, token estimates, and tool counts."""
    log_store = _get_state(request, "log_store")
    return log_store.stats()


@router.get("/export")
async def export_logs(
    request: Request,
    format: Literal["md", "jsonl", "json"] = Query(default="jsonl"),
) -> Response:
    """Download logged requests in md, jsonl, or json format."""
    log_store = _get_state(request, "log_store")
    content, media_type = log_store.export(format)
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="bridge_log.{format}"'},
    )


@router.post("/sync")
async def sync_storage(request: Request) -> dict[str, Any]:
    """Trigger an immediate storage backend sync."""
    storage_backend = _get_state(request, "storage_backend")
    sync_status = await _maybe_await(storage_backend.sync_now())
    sync_dict = sync_status.model_dump() if hasattr(sync_status, "model_dump") else sync_status
    ok = (
        sync_dict.get("last_sync_status") != "error"
        if isinstance(sync_dict, dict)
        else True
    )
    return {"ok": ok, "sync": sync_dict}


@router.post("/pause")
async def pause_queue(request: Request) -> dict[str, bool]:
    """Pause processing of incoming /v1/messages jobs."""
    job_manager = _get_state(request, "job_manager")
    await _maybe_await(job_manager.pause("manual"))
    return {"paused": True}


@router.post("/resume")
async def resume_queue(request: Request) -> JSONResponse:
    """Verify browser health and resume processing of incoming /v1/messages jobs."""
    job_manager = _get_state(request, "job_manager")
    result = await _maybe_await(job_manager.resume())
    if isinstance(result, tuple) and len(result) == 2:
        ok, state = bool(result[0]), str(result[1])
    else:
        driver = _get_state(request, "driver")
        state = str(driver.get_state().get("bridge_state", "unknown"))
        ok = bool(result) if isinstance(result, bool) else (state == "ready")

    if not ok:
        return JSONResponse(
            status_code=409,
            content={
                "paused": True,
                "bridge_state": state,
                "detail": f"Cannot resume: browser state is {state}",
            },
        )
    return JSONResponse(status_code=200, content={"paused": False, "bridge_state": state})


@router.post("/restart-browser")
async def restart_browser(request: Request) -> JSONResponse:
    """Restart the Playwright browser driver safely through the job manager."""
    job_manager = _get_state(request, "job_manager")
    try:
        res = await _maybe_await(job_manager.restart_browser())
    except BrowserUnavailableError as exc:
        logger.warning("Failed to restart browser: %s", exc)
        return JSONResponse(
            status_code=503,
            content={
                "ok": False,
                "bridge_state": exc.bridge_state,
                "detail": str(exc),
            },
        )
    if isinstance(res, dict) and "bridge_state" in res:
        bridge_state = res["bridge_state"]
    else:
        driver = _get_state(request, "driver")
        bridge_state = driver.get_state()["bridge_state"]
    return JSONResponse(status_code=200, content={"ok": True, "bridge_state": bridge_state})


@router.post("/screenshot")
async def capture_screenshot(request: Request) -> Response:
    """Capture a live PNG screenshot of the browser page."""
    driver = _get_state(request, "driver")
    try:
        png_bytes = await _maybe_await(driver.screenshot())
    except Exception as exc:
        logger.warning("Failed to capture browser screenshot: %s", exc)
        raise AnthropicHTTPException(
            503,
            "overloaded_error",
            "Browser screenshot unavailable",
        ) from exc
    return Response(content=png_bytes, media_type="image/png")


@router.post("/cancel/{job_id}")
async def cancel_job(request: Request, job_id: str) -> dict[str, Any]:
    """Cancel a queued or running job by ID."""
    job_manager = _get_state(request, "job_manager")
    cancelled = await _maybe_await(job_manager.cancel(job_id))
    return {"cancelled": bool(cancelled), "job_id": job_id}


@router.get("/sites")
async def list_target_sites(request: Request) -> dict[str, Any]:
    """Return available target site profiles from sites.json and the active target."""
    settings: Settings = _get_state(request, "settings")
    driver = _get_state(request, "driver")
    if hasattr(driver, "list_available_sites"):
        sites = list(driver.list_available_sites())
    else:
        configs = load_site_configs(settings.DATA_DIR)
        sites = sorted(name for name in configs if name != "template")
    active = str(driver.get_state().get("target_site", settings.TARGET_SITE))
    return {"sites": sites, "active": active}


@router.get("/config", response_model=RuntimeConfig)
async def get_runtime_config(request: Request) -> RuntimeConfig:
    """Return current runtime-mutable bridge configuration."""
    runtime_config: RuntimeConfigManager = _get_state(request, "runtime_config")
    return runtime_config.get()


@router.put("/config", response_model=RuntimeConfig)
async def update_runtime_config(
    request: Request,
    patch: RuntimeConfigPatch,
) -> RuntimeConfig:
    """Update runtime-mutable bridge configuration and emit an SSE event."""
    settings: Settings = _get_state(request, "settings")
    runtime_config: RuntimeConfigManager = _get_state(request, "runtime_config")
    event_bus = _get_state(request, "event_bus")
    driver = _get_state(request, "driver")
    job_manager = getattr(request.app.state, "job_manager", None)

    if patch.target_site is not None:
        configs = load_site_configs(settings.DATA_DIR)
        if patch.target_site not in configs or patch.target_site == "template":
            raise AnthropicHTTPException(
                400,
                "invalid_request_error",
                f"Unknown target_site '{patch.target_site}'",
            )

    updated = runtime_config.update(patch)
    current_site = str(driver.get_state().get("target_site", ""))
    if patch.target_site is not None and patch.target_site != current_site:
        if job_manager is not None and hasattr(job_manager, "switch_target_site"):
            await _maybe_await(job_manager.switch_target_site(updated.target_site))
        elif hasattr(driver, "switch_target_site"):
            await _maybe_await(driver.switch_target_site(updated.target_site))

    await event_bus.emit("config_updated", updated.model_dump())
    return updated


@router.get("/connection")
async def get_connection_info(request: Request) -> dict[str, str]:
    """Return ready-to-copy agent connection details (never includes ADMIN_API_KEY)."""
    settings: Settings = _get_state(request, "settings")
    key_manager: KeyManager = _get_state(request, "key_manager")

    base_url = (settings.PUBLIC_BASE_URL or str(request.base_url)).rstrip("/")
    agent_key = key_manager.agent_key
    model = "web-bridge"

    env_lines = "\n".join(
        [
            f"ANTHROPIC_BASE_URL={base_url}",
            f"ANTHROPIC_AUTH_TOKEN={agent_key}",
            f"ANTHROPIC_MODEL={model}",
            f"ANTHROPIC_SMALL_FAST_MODEL={model}",
        ]
    )
    curl_example = (
        f"curl -sS {base_url}/v1/messages \\\n"
        '  -H "content-type: application/json" \\\n'
        f'  -H "x-api-key: {agent_key}" \\\n'
        '  -H "anthropic-version: 2023-06-01" \\\n'
        '  -d \'{"model":"web-bridge","max_tokens":256,'
        '"messages":[{"role":"user","content":"Reply with OK"}]}\''
    )

    return {
        "base_url": base_url,
        "model": model,
        "env_lines": env_lines,
        "curl_example": curl_example,
    }


@router.post("/keys/rotate-agent")
async def rotate_agent_key(request: Request) -> dict[str, str]:
    """Rotate the active agent API key, persist it, and notify SSE listeners."""
    key_manager: KeyManager = _get_state(request, "key_manager")
    event_bus = _get_state(request, "event_bus")
    new_key = key_manager.rotate_agent_key()
    await event_bus.emit(
        "agent_key_rotated",
        {"rotated_at": datetime.now(UTC).isoformat()},
    )
    return {"agent_api_key": new_key}
