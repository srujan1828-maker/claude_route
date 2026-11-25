"""API key management, constant-time authentication, and Anthropic error helpers."""

from __future__ import annotations

import hmac
import logging
import os
import secrets
import tempfile
import threading
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)


def anthropic_error(status_code: int, error_type: str, message: str) -> JSONResponse:
    """Build an Anthropic-compatible JSON error response."""
    return JSONResponse(
        status_code=status_code,
        content={
            "type": "error",
            "error": {
                "type": error_type,
                "message": message,
            },
        },
    )


class AnthropicHTTPException(HTTPException):
    """HTTPException carrying an Anthropic error type and message."""

    def __init__(self, status_code: int, error_type: str, message: str) -> None:
        self.error_type = error_type
        self.error_message = message
        super().__init__(
            status_code=status_code,
            detail={
                "type": "error",
                "error": {
                    "type": error_type,
                    "message": message,
                },
            },
        )


class KeyManager:
    """Thread-safe key store supporting atomic rotation and persistent agent keys."""

    def __init__(self, initial_agent_key: str, admin_key: str, data_dir: Path) -> None:
        self._lock = threading.RLock()
        self._data_dir = Path(data_dir)
        self._key_file = self._data_dir / "agent_key.txt"
        self._admin_key = admin_key
        self._agent_key = initial_agent_key

        if self._key_file.exists():
            try:
                persisted = self._key_file.read_text(encoding="utf-8").strip()
                if persisted:
                    self._agent_key = persisted
                    logger.info("Loaded persisted agent key from disk")
            except OSError:
                logger.warning("Failed to read persisted agent key file; falling back to env key")

    @property
    def agent_key(self) -> str:
        with self._lock:
            return self._agent_key

    @property
    def admin_key(self) -> str:
        return self._admin_key

    def matches_agent_key(self, candidate: str) -> bool:
        """Constant-time check against the active agent key."""
        with self._lock:
            active = self._agent_key
        if not candidate or not active:
            return False
        return hmac.compare_digest(candidate.encode("utf-8"), active.encode("utf-8"))

    def matches_admin_key(self, candidate: str) -> bool:
        """Constant-time check against the configured admin key."""
        active = self._admin_key
        if not candidate or not active:
            return False
        return hmac.compare_digest(candidate.encode("utf-8"), active.encode("utf-8"))

    def verify_agent_key(self, candidate: str) -> str:
        """Return 'ok' if candidate matches active agent key, else 'invalid'."""
        return "ok" if self.matches_agent_key(candidate) else "invalid"

    def verify_admin_key(self, candidate: str) -> str:
        """Return 'ok' if candidate matches configured admin key, else 'invalid'."""
        return "ok" if self.matches_admin_key(candidate) else "invalid"

    def rotate_agent_key(self) -> str:
        """Generate a new agent key, persist atomically with 0600 mode, and activate it."""
        new_key = "sk-bridge-" + secrets.token_urlsafe(24)
        with self._lock:
            self._data_dir.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                dir=str(self._data_dir),
                prefix=".agent_key_",
                suffix=".tmp",
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(new_key + "\n")
                    fh.flush()
                    os.fsync(fh.fileno())
                if os.name == "posix":
                    os.chmod(tmp_name, 0o600)
                os.replace(tmp_name, self._key_file)
                if os.name == "posix":
                    os.chmod(self._key_file, 0o600)
            except Exception:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
                raise
            self._agent_key = new_key
            logger.info("Agent API key rotated")
            return new_key


def extract_api_key(request: Request) -> str | None:
    """Extract an API key from x-api-key or Authorization: Bearer headers."""
    x_api_key = request.headers.get("x-api-key")
    if x_api_key is not None:
        stripped = x_api_key.strip()
        if stripped:
            return stripped

    auth_header = request.headers.get("authorization")
    if auth_header is not None:
        parts = auth_header.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            token = parts[1].strip()
            if token:
                return token
    return None


extract_bearer_or_x_api_key = extract_api_key


def _get_key_manager(request: Request) -> KeyManager:
    key_manager = getattr(request.app.state, "key_manager", None)
    if key_manager is None:
        raise AnthropicHTTPException(500, "api_error", "Authentication subsystem not initialized")
    return key_manager


def require_agent_key(request: Request) -> str:
    """FastAPI dependency requiring the active AGENT_API_KEY (rejects admin key with 403)."""
    key = extract_api_key(request)
    if key is None:
        raise AnthropicHTTPException(401, "authentication_error", "Missing API key")

    key_manager = _get_key_manager(request)
    is_agent = key_manager.matches_agent_key(key)
    is_admin = key_manager.matches_admin_key(key)

    if is_admin and not is_agent:
        raise AnthropicHTTPException(
            403,
            "permission_error",
            "Admin key is not permitted on /v1 endpoints",
        )
    if not is_agent:
        raise AnthropicHTTPException(401, "authentication_error", "Invalid API key")
    return key


def require_admin_key(request: Request) -> str:
    """FastAPI dependency requiring ADMIN_API_KEY (rejects agent key with 403)."""
    key = extract_api_key(request)
    if key is None:
        raise AnthropicHTTPException(401, "authentication_error", "Missing API key")

    key_manager = _get_key_manager(request)
    is_admin = key_manager.matches_admin_key(key)
    is_agent = key_manager.matches_agent_key(key)

    if is_agent and not is_admin:
        raise AnthropicHTTPException(
            403,
            "permission_error",
            "Agent key is not permitted on /admin endpoints",
        )
    if not is_admin:
        raise AnthropicHTTPException(401, "authentication_error", "Invalid API key")
    return key
