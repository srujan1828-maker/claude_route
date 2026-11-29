"""WebSocket endpoint for the Chrome Extension connector."""

from __future__ import annotations

import hmac
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/extension", tags=["extension"])


def _extract_ws_token(websocket: WebSocket) -> str | None:
    token = websocket.query_params.get("token")
    if token and token.strip():
        return token.strip()
    x_api_key = websocket.headers.get("x-api-key")
    if x_api_key and x_api_key.strip():
        return x_api_key.strip()
    auth = websocket.headers.get("authorization")
    if auth:
        parts = auth.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            return parts[1].strip()
    return None


def _is_valid_extension_token(websocket: WebSocket, candidate: str | None) -> bool:
    if not candidate:
        return False
    settings = getattr(websocket.app.state, "settings", None)
    if settings is None:
        return False
    ext_key = str(getattr(settings, "EXTENSION_KEY", "") or "").strip()
    admin_key = str(getattr(settings, "ADMIN_API_KEY", "") or "").strip()
    if ext_key and hmac.compare_digest(candidate, ext_key):
        return True
    return bool(admin_key and hmac.compare_digest(candidate, admin_key))


@router.websocket("/ws")
async def extension_websocket(websocket: WebSocket) -> None:
    """Persistent WebSocket channel between backend and the Chrome Extension."""
    token = _extract_ws_token(websocket)
    if not _is_valid_extension_token(websocket, token):
        await websocket.close(code=4401, reason="Unauthorized")
        return

    driver = getattr(websocket.app.state, "driver", None)
    if driver is None or not hasattr(driver, "attach_socket"):
        await websocket.close(
            code=4409,
            reason="Backend is not running in extension mode (set DRIVER_MODE=extension).",
        )
        return

    await websocket.accept()
    await driver.attach_socket(websocket)
    try:
        while True:
            payload = await websocket.receive_json()
            if isinstance(payload, dict):
                await driver.handle_message(websocket, payload)
    except WebSocketDisconnect:
        logger.info("Chrome extension disconnected")
    except Exception:
        logger.exception("Chrome extension WebSocket error")
    finally:
        await driver.detach_socket(websocket)
