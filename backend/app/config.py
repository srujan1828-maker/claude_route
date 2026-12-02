"""Configuration settings and runtime config management for WebChat Bridge."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.models import RuntimeConfig, RuntimeConfigPatch

logger = logging.getLogger(__name__)


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    HOST: str = "0.0.0.0"
    PORT: int = 8000
    ENV: Literal["development", "production"] = "development"
    DATA_DIR: Path = Path("/data")

    AGENT_API_KEY: str = "dev-agent-key-change-me"
    ADMIN_API_KEY: str = "dev-admin-key-change-me"
    FRONTEND_ORIGIN: str = "http://localhost:3000"

    RATE_LIMIT_AGENT: str = "30/minute"
    RATE_LIMIT_ADMIN: str = "120/minute"
    MAX_BODY_BYTES: int = 2_097_152

    HEADLESS: bool = False
    MOCK_MODE: bool = False
    MOCK_SITE_URL: str = "http://127.0.0.1:8099"
    TARGET_SITE: str = "chatgpt"
    DRIVER_MODE: Literal["playwright", "extension"] = "playwright"
    EXTENSION_KEY: str = ""

    CONVERSATION_MODE: Literal["new_chat", "reuse"] = "reuse"
    REPLY_TIMEOUT_SECONDS: int = 180
    REPLY_STABLE_SECONDS: float = 1.5
    MAX_TOOL_RESULT_CHARS: int = 12000
    MAX_PROMPT_CHARS: int = 48000
    AUTO_FAILOVER: bool = True
    OBSIDIAN_ENABLED: bool = True
    OBSIDIAN_VAULT_PATH: str = ""
    OBSIDIAN_MAX_CONTEXT_CHARS: int = 4000
    QUEUE_MAX_SIZE: int = 20
    LOG_FULL_PROMPTS: bool = False

    STORAGE_BACKEND: Literal["drive", "local", "s3"] = "local"
    DRIVE_SYNC_SECONDS: int = 30
    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLIENT_SECRET: str = ""
    GOOGLE_REFRESH_TOKEN: str = ""
    DRIVE_FILE_ID: str = ""

    S3_BUCKET: str = ""
    S3_KEY: str = "bridge_log.jsonl"
    S3_REGION: str = "us-east-1"

    PUBLIC_BASE_URL: str = "http://localhost:8000"
    VERSION: str = "0.1.0"

    @model_validator(mode="after")
    def _apply_mock_mode_target(self) -> Settings:
        if self.MOCK_MODE:
            self.TARGET_SITE = "mock"
        return self


def _validate_secret_value(name: str, value: str) -> None:
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{name} must not be empty in production")
    if len(stripped) < 16:
        raise ValueError(f"{name} must be at least 16 characters in production")
    if stripped.lower().startswith("dev-"):
        raise ValueError(f"{name} must not start with 'dev-' in production")
    if stripped.lower() == "changeme":
        raise ValueError(f"{name} must not be 'changeme' in production")


def validate_production_secrets(settings: Settings) -> None:
    """Reject insecure or identical API keys when ENV == 'production'."""
    if settings.ENV != "production":
        return
    _validate_secret_value("AGENT_API_KEY", settings.AGENT_API_KEY)
    _validate_secret_value("ADMIN_API_KEY", settings.ADMIN_API_KEY)
    if settings.AGENT_API_KEY == settings.ADMIN_API_KEY:
        raise ValueError("AGENT_API_KEY and ADMIN_API_KEY must be distinct in production")


class RuntimeConfigManager:
    """Thread-safe manager for runtime-mutable bridge configuration."""

    def __init__(
        self,
        settings: Settings | None = None,
        persist_path: Path | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._persist_path = Path(persist_path) if persist_path is not None else None
        if settings is not None:
            self._config = RuntimeConfig(
                reply_timeout_seconds=settings.REPLY_TIMEOUT_SECONDS,
                reply_stable_seconds=settings.REPLY_STABLE_SECONDS,
                conversation_mode=settings.CONVERSATION_MODE,
                log_full_prompts=settings.LOG_FULL_PROMPTS,
                max_tool_result_chars=settings.MAX_TOOL_RESULT_CHARS,
                max_prompt_chars=settings.MAX_PROMPT_CHARS,
                target_site=settings.TARGET_SITE,
                auto_failover=settings.AUTO_FAILOVER,
                obsidian_enabled=settings.OBSIDIAN_ENABLED,
                obsidian_vault_path=settings.OBSIDIAN_VAULT_PATH,
                obsidian_max_context_chars=settings.OBSIDIAN_MAX_CONTEXT_CHARS,
            )
        else:
            self._config = RuntimeConfig()

        if self._persist_path is not None and self._persist_path.exists():
            try:
                raw = json.loads(self._persist_path.read_text(encoding="utf-8"))
                patch = RuntimeConfigPatch.model_validate(raw)
                self._apply_patch(patch)
            except Exception:
                logger.warning("Ignoring unreadable runtime config override file")

        if settings is not None and settings.MOCK_MODE:
            self._config = self._config.model_copy(update={"target_site": "mock"})

    def _apply_patch(self, patch: RuntimeConfigPatch) -> None:
        updates = patch.model_dump(exclude_none=True)
        if updates:
            self._config = self._config.model_copy(update=updates)

    def _persist_locked(self) -> None:
        assert self._persist_path is not None
        self._persist_path.parent.mkdir(parents=True, exist_ok=True)
        payload = self._config.model_dump_json(indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self._persist_path.parent),
            prefix=".runtime_config_",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, self._persist_path)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

    def get(self) -> RuntimeConfig:
        """Return a snapshot copy of the current runtime configuration."""
        with self._lock:
            return self._config.model_copy()

    def update(self, patch: RuntimeConfigPatch) -> RuntimeConfig:
        """Apply partial updates and return the updated runtime configuration."""
        with self._lock:
            self._apply_patch(patch)
            if self._persist_path is not None:
                self._persist_locked()
            return self._config.model_copy()
