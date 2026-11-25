"""Storage backend implementations for log persistence (Local, Google Drive, S3)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from abc import ABC, abstractmethod
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from app.models import StorageSyncStatus
from app.storage.redaction import redact_secrets

logger = logging.getLogger(__name__)

GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_DRIVE_UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files/{file_id}"
SHUTDOWN_FLUSH_TIMEOUT_SECONDS = 5.0


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


class StorageBackend(ABC):
    """Abstract interface for log storage synchronization backends."""

    @abstractmethod
    def notify_dirty(self) -> None:
        """Mark the underlying file as modified and schedule synchronization."""

    @abstractmethod
    async def sync_now(self) -> StorageSyncStatus:
        """Synchronize immediately and return current sync status."""

    @abstractmethod
    async def shutdown(self) -> None:
        """Flush any pending changes and release backend resources."""

    @abstractmethod
    def status(self) -> StorageSyncStatus:
        """Return the current synchronization status snapshot."""


class LocalStorageBackend(StorageBackend):
    """Local-only storage backend (no remote upload; file is already on disk)."""

    def __init__(self, file_path: Path) -> None:
        self._file_path = Path(file_path)
        self._last_sync_at: str | None = None
        self._last_sync_status: str = "idle"
        self._dirty: bool = False

    def notify_dirty(self) -> None:
        self._dirty = False
        self._last_sync_at = _now_iso()
        self._last_sync_status = "ok"

    async def sync_now(self) -> StorageSyncStatus:
        self._dirty = False
        self._last_sync_at = _now_iso()
        self._last_sync_status = "ok"
        return self.status()

    async def shutdown(self) -> None:
        self._dirty = False

    def status(self) -> StorageSyncStatus:
        return StorageSyncStatus(
            backend="local",
            last_sync_at=self._last_sync_at,
            last_sync_status=self._last_sync_status,
            last_error=None,
            dirty=self._dirty,
            target_url=str(self._file_path),
            file_id=None,
        )


class _DebouncedRemoteBackend(StorageBackend):
    """Shared debounced background sync, retry backoff, and shutdown flush logic."""

    backend_name: str = "remote"

    def __init__(
        self,
        file_path: Path,
        debounce_seconds: float = 30.0,
        event_bus: Any | None = None,
        max_retries: int = 3,
        backoff_base: float = 1.0,
        file_lock: threading.Lock | None = None,
    ) -> None:
        self._file_path = Path(file_path)
        self._debounce_seconds = max(0.0, float(debounce_seconds))
        self._event_bus = event_bus
        self._max_retries = max(0, int(max_retries))
        self._backoff_base = max(0.0, float(backoff_base))
        self._file_lock = file_lock

        self._dirty = False
        self._shutting_down = False
        self._closed = False
        self._last_sync_at: str | None = None
        self._last_sync_status: str = "idle"
        self._last_error: str | None = None

        self._sync_lock = asyncio.Lock()
        self._wake_event: asyncio.Event | None = None
        self._debounce_task: asyncio.Task[None] | None = None

    def _get_wake_event(self) -> asyncio.Event:
        if self._wake_event is None:
            self._wake_event = asyncio.Event()
        return self._wake_event

    def _target_url(self) -> str | None:
        return None

    def _file_id_value(self) -> str | None:
        return None

    @abstractmethod
    async def _upload_once(self, payload: bytes, timeout_seconds: float | None = None) -> None:
        """Perform a single upload attempt; raise on failure."""

    def _on_attempt_error(self, exc: Exception) -> None:
        """Hook for subclasses to react to an upload failure before retry."""

    async def _emit_event(self, event_type: str, data: dict[str, Any]) -> None:
        if self._event_bus is None:
            return
        try:
            emit_fn = getattr(self._event_bus, "emit", None)
            if emit_fn is None:
                return
            result = emit_fn(event_type, data)
            if asyncio.iscoroutine(result):
                await result
        except Exception:
            logger.debug("Failed to emit storage event %s", event_type, exc_info=True)

    def notify_dirty(self) -> None:
        self._dirty = True
        if self._shutting_down or self._closed:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._debounce_task is None or self._debounce_task.done():
            self._get_wake_event().clear()
            self._debounce_task = loop.create_task(self._debounced_sync())

    async def _debounced_sync(self) -> None:
        wake = self._get_wake_event()
        while self._dirty and not self._shutting_down and not self._closed:
            if wake.is_set():
                break
            try:
                await asyncio.wait_for(wake.wait(), timeout=self._debounce_seconds)
                break
            except TimeoutError:
                pass

            if not self._dirty or self._shutting_down or self._closed or wake.is_set():
                break
            await self._sync_with_lock()
            if self._last_sync_status == "error":
                break

    async def _wake_and_wait_debounce(self, timeout: float | None = None) -> None:
        """Signal any sleeping debounce loop to wake without cancelling an active upload."""
        self._get_wake_event().set()
        task = self._debounce_task
        current = asyncio.current_task()
        if task is not None and not task.done() and task is not current:
            if timeout is None:
                await task
            else:
                try:
                    await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
                except TimeoutError:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
        if self._debounce_task is not None and self._debounce_task.done():
            self._debounce_task = None

    def _read_payload_sync(self) -> bytes:
        if self._file_lock is not None:
            with self._file_lock:
                return self._file_path.read_bytes() if self._file_path.exists() else b""
        return self._file_path.read_bytes() if self._file_path.exists() else b""

    async def _sync_with_lock(
        self,
        *,
        max_retries: int | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        retries = self._max_retries if max_retries is None else max(0, int(max_retries))
        async with self._sync_lock:
            payload = await asyncio.to_thread(self._read_payload_sync)
            self._dirty = False
            last_err: str | None = None

            for attempt in range(retries + 1):
                try:
                    await self._upload_once(payload, timeout_seconds=timeout_seconds)
                    self._last_sync_at = _now_iso()
                    self._last_sync_status = "ok"
                    self._last_error = None
                    await self._emit_event(
                        "storage_sync_ok",
                        {
                            "backend": self.backend_name,
                            "last_sync_at": self._last_sync_at,
                            "file_id": self._file_id_value(),
                        },
                    )
                    return
                except asyncio.CancelledError:
                    self._dirty = True
                    raise
                except Exception as exc:
                    self._on_attempt_error(exc)
                    last_err = redact_secrets(str(exc)) or exc.__class__.__name__
                    if attempt < retries:
                        delay = self._backoff_base * (2**attempt)
                        if delay > 0:
                            await asyncio.sleep(delay)

            self._dirty = True
            self._last_sync_status = "error"
            self._last_error = last_err or "Storage sync failed"
            logger.warning("%s sync failed: %s", self.backend_name, self._last_error)
            await self._emit_event(
                "storage_sync_error",
                {
                    "backend": self.backend_name,
                    "error": self._last_error,
                    "file_id": self._file_id_value(),
                },
            )

    async def sync_now(self) -> StorageSyncStatus:
        await self._wake_and_wait_debounce()
        try:
            await self._sync_with_lock()
        except Exception as exc:
            self._last_sync_status = "error"
            self._last_error = redact_secrets(str(exc))
            logger.warning("Unexpected error in sync_now: %s", self._last_error)
        return self.status()

    async def shutdown(self) -> None:
        self._shutting_down = True
        await self._wake_and_wait_debounce(timeout=SHUTDOWN_FLUSH_TIMEOUT_SECONDS)
        if self._dirty:
            try:
                await self._sync_with_lock(
                    max_retries=0,
                    timeout_seconds=SHUTDOWN_FLUSH_TIMEOUT_SECONDS,
                )
            except Exception as exc:
                self._last_sync_status = "error"
                self._last_error = redact_secrets(str(exc))
                logger.warning("Failed to flush storage on shutdown: %s", self._last_error)
        self._closed = True

    def status(self) -> StorageSyncStatus:
        return StorageSyncStatus(
            backend=self.backend_name,
            last_sync_at=self._last_sync_at,
            last_sync_status=self._last_sync_status,
            last_error=self._last_error,
            dirty=self._dirty,
            target_url=self._target_url(),
            file_id=self._file_id_value(),
        )


class DriveStorageBackend(_DebouncedRemoteBackend):
    """Google Drive single-file in-place sync via OAuth2 refresh token."""

    backend_name = "drive"

    def __init__(
        self,
        file_path: Path,
        client_id: str,
        client_secret: str,
        refresh_token: str,
        file_id: str,
        debounce_seconds: float = 30.0,
        event_bus: Any | None = None,
        client: httpx.AsyncClient | None = None,
        max_retries: int = 3,
        backoff_base: float = 1.0,
        file_lock: threading.Lock | None = None,
    ) -> None:
        super().__init__(
            file_path=file_path,
            debounce_seconds=debounce_seconds,
            event_bus=event_bus,
            max_retries=max_retries,
            backoff_base=backoff_base,
            file_lock=file_lock,
        )
        self._client_id = client_id
        self._client_secret = client_secret
        self._refresh_token = refresh_token
        self._file_id = file_id
        self._client = client
        self._owns_client = client is None
        self._access_token: str | None = None
        self._token_expires_at: float = 0.0

    def _target_url(self) -> str:
        return f"https://drive.google.com/file/d/{self._file_id}/view"

    def _file_id_value(self) -> str:
        return self._file_id

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=30.0)
            self._owns_client = True
        return self._client

    async def _ensure_access_token(
        self,
        client: httpx.AsyncClient,
        timeout_seconds: float | None = None,
    ) -> str:
        if self._access_token and time.monotonic() < self._token_expires_at:
            return self._access_token

        post_kwargs: dict[str, Any] = {
            "data": {
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "refresh_token": self._refresh_token,
                "grant_type": "refresh_token",
            }
        }
        if timeout_seconds is not None:
            post_kwargs["timeout"] = timeout_seconds

        resp = await client.post(GOOGLE_TOKEN_URL, **post_kwargs)
        resp.raise_for_status()
        data = resp.json()
        token = data.get("access_token")
        if not token:
            raise RuntimeError("OAuth token response missing access_token")
        expires_in = float(data.get("expires_in", 3600))
        self._access_token = str(token)
        self._token_expires_at = time.monotonic() + max(0.0, expires_in - 60.0)
        return self._access_token

    def _on_attempt_error(self, exc: Exception) -> None:
        if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 401:
            self._access_token = None
            self._token_expires_at = 0.0

    async def _upload_with_client(
        self,
        client: httpx.AsyncClient,
        payload: bytes,
        timeout_seconds: float | None = None,
    ) -> None:
        token = await self._ensure_access_token(client, timeout_seconds=timeout_seconds)
        upload_url = GOOGLE_DRIVE_UPLOAD_URL.format(file_id=self._file_id)
        patch_kwargs: dict[str, Any] = {
            "params": {"uploadType": "media"},
            "headers": {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/x-ndjson",
            },
            "content": payload,
        }
        if timeout_seconds is not None:
            patch_kwargs["timeout"] = timeout_seconds

        resp = await client.patch(upload_url, **patch_kwargs)
        resp.raise_for_status()

    async def _upload_once(self, payload: bytes, timeout_seconds: float | None = None) -> None:
        if self._closed and self._owns_client:
            async with httpx.AsyncClient(timeout=timeout_seconds or 30.0) as temp_client:
                await self._upload_with_client(temp_client, payload, timeout_seconds)
            return

        client = self._get_client()
        await self._upload_with_client(client, payload, timeout_seconds)

    async def shutdown(self) -> None:
        try:
            await super().shutdown()
        finally:
            self._closed = True
            if self._owns_client and self._client is not None:
                await self._client.aclose()
                self._client = None


class S3StorageBackend(_DebouncedRemoteBackend):
    """Amazon S3 storage backend using boto3 in a thread executor."""

    backend_name = "s3"

    def __init__(
        self,
        file_path: Path,
        bucket: str,
        key: str = "bridge_log.jsonl",
        region: str = "us-east-1",
        debounce_seconds: float = 30.0,
        event_bus: Any | None = None,
        s3_client: Any | None = None,
        max_retries: int = 3,
        backoff_base: float = 1.0,
        file_lock: threading.Lock | None = None,
    ) -> None:
        super().__init__(
            file_path=file_path,
            debounce_seconds=debounce_seconds,
            event_bus=event_bus,
            max_retries=max_retries,
            backoff_base=backoff_base,
            file_lock=file_lock,
        )
        self._bucket = bucket
        self._key = key
        self._region = region
        self._s3_client = s3_client

    def _target_url(self) -> str:
        return f"s3://{self._bucket}/{self._key}"

    def _get_s3_client(self) -> Any:
        if self._s3_client is None:
            import boto3

            self._s3_client = boto3.client("s3", region_name=self._region)
        return self._s3_client

    async def _upload_once(self, payload: bytes, timeout_seconds: float | None = None) -> None:
        client = self._get_s3_client()
        coro = asyncio.to_thread(
            client.put_object,
            Bucket=self._bucket,
            Key=self._key,
            Body=payload,
            ContentType="application/x-ndjson",
        )
        if timeout_seconds is not None:
            await asyncio.wait_for(coro, timeout=timeout_seconds)
        else:
            await coro


def create_storage_backend(
    settings: Any,
    log_path: Path,
    event_bus: Any | None = None,
    file_lock: threading.Lock | None = None,
) -> StorageBackend:
    """Instantiate the configured StorageBackend from application settings."""
    backend_type = getattr(settings, "STORAGE_BACKEND", "local")
    debounce = float(getattr(settings, "DRIVE_SYNC_SECONDS", 30))

    if backend_type == "drive":
        client_id = getattr(settings, "GOOGLE_CLIENT_ID", "")
        client_secret = getattr(settings, "GOOGLE_CLIENT_SECRET", "")
        refresh_token = getattr(settings, "GOOGLE_REFRESH_TOKEN", "")
        file_id = getattr(settings, "DRIVE_FILE_ID", "")
        if client_id and client_secret and refresh_token and file_id:
            return DriveStorageBackend(
                file_path=log_path,
                client_id=client_id,
                client_secret=client_secret,
                refresh_token=refresh_token,
                file_id=file_id,
                debounce_seconds=debounce,
                event_bus=event_bus,
                file_lock=file_lock,
            )
        logger.warning(
            "STORAGE_BACKEND=drive requested but Google Drive credentials/file_id are incomplete; "
            "falling back to local storage"
        )
        return LocalStorageBackend(log_path)

    if backend_type == "s3":
        bucket = getattr(settings, "S3_BUCKET", "")
        if bucket:
            return S3StorageBackend(
                file_path=log_path,
                bucket=bucket,
                key=getattr(settings, "S3_KEY", "bridge_log.jsonl"),
                region=getattr(settings, "S3_REGION", "us-east-1"),
                debounce_seconds=debounce,
                event_bus=event_bus,
                file_lock=file_lock,
            )
        logger.warning(
            "STORAGE_BACKEND=s3 requested but S3_BUCKET is empty; falling back to local storage"
        )
        return LocalStorageBackend(log_path)

    return LocalStorageBackend(log_path)
