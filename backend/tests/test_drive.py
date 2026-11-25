"""Unit tests for StorageBackend implementations (Local, Google Drive, S3)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from app.storage.drive import (
    DriveStorageBackend,
    LocalStorageBackend,
    S3StorageBackend,
    create_storage_backend,
)


async def test_local_storage_backend(tmp_path: Path) -> None:
    log_path = tmp_path / "bridge_log.jsonl"
    backend = LocalStorageBackend(log_path)

    assert backend.status().backend == "local"
    assert backend.status().last_sync_status == "idle"

    backend.notify_dirty()
    assert backend.status().last_sync_status == "ok"

    st = await backend.sync_now()
    assert st.last_sync_status == "ok"
    assert st.dirty is False
    await backend.shutdown()


async def test_drive_token_refresh_and_in_place_patch(tmp_path: Path) -> None:
    log_path = tmp_path / "bridge_log.jsonl"
    log_path.write_text('{"id":"1"}\n', encoding="utf-8")

    requests_seen: list[tuple[str, str, bytes, str | None]] = []
    token_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_calls
        requests_seen.append(
            (
                request.method,
                str(request.url),
                request.content,
                request.headers.get("authorization"),
            )
        )
        if str(request.url) == "https://oauth2.googleapis.com/token":
            token_calls += 1
            return httpx.Response(
                200,
                json={"access_token": f"tok_{token_calls}", "expires_in": 3600},
            )
        if request.method == "PATCH" and "file_abc123" in str(request.url):
            return httpx.Response(200, json={"id": "file_abc123"})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        backend = DriveStorageBackend(
            file_path=log_path,
            client_id="cid",
            client_secret="csec",
            refresh_token="rtok",
            file_id="file_abc123",
            debounce_seconds=30.0,
            client=client,
            backoff_base=0.01,
        )

        st1 = await backend.sync_now()
        assert st1.last_sync_status == "ok"
        assert st1.dirty is False
        assert st1.file_id == "file_abc123"

        # Second sync reuses cached access token and patches the exact same file_id
        log_path.write_text('{"id":"1"}\n{"id":"2"}\n', encoding="utf-8")
        st2 = await backend.sync_now()
        assert st2.last_sync_status == "ok"
        await backend.shutdown()

    assert token_calls == 1
    patch_reqs = [r for r in requests_seen if r[0] == "PATCH"]
    assert len(patch_reqs) == 2
    for method, url, _, auth in patch_reqs:
        assert method == "PATCH"
        assert url == "https://www.googleapis.com/upload/drive/v3/files/file_abc123?uploadType=media"
        assert auth == "Bearer tok_1"
    assert not any(
        m == "POST" and "drive/v3/files" in u for m, u, _, _ in requests_seen
    )


async def test_drive_debounce_coalesces_multiple_writes(tmp_path: Path) -> None:
    log_path = tmp_path / "bridge_log.jsonl"
    patch_bodies: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://oauth2.googleapis.com/token":
            return httpx.Response(200, json={"access_token": "tok_deb", "expires_in": 3600})
        if request.method == "PATCH":
            patch_bodies.append(request.content)
            return httpx.Response(200, json={"id": "fid_1"})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        backend = DriveStorageBackend(
            file_path=log_path,
            client_id="cid",
            client_secret="csec",
            refresh_token="rtok",
            file_id="fid_1",
            debounce_seconds=0.2,
            client=client,
            backoff_base=0.01,
        )

        for i in range(5):
            log_path.write_bytes(f'{{"n":{i}}}\n'.encode())
            backend.notify_dirty()
            await asyncio.sleep(0)

        assert len(patch_bodies) == 0
        await asyncio.sleep(0.3)
        await backend.shutdown()

    assert len(patch_bodies) == 1
    assert patch_bodies[0] == b'{"n":4}\n'


async def test_drive_retries_exponential_backoff_on_500_and_401(tmp_path: Path) -> None:
    log_path = tmp_path / "bridge_log.jsonl"
    log_path.write_text('{"id":"retry"}\n', encoding="utf-8")

    token_calls = 0
    patch_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_calls, patch_calls
        if str(request.url) == "https://oauth2.googleapis.com/token":
            token_calls += 1
            return httpx.Response(
                200, json={"access_token": f"tok_{token_calls}", "expires_in": 3600}
            )
        if request.method == "PATCH":
            patch_calls += 1
            if patch_calls == 1:
                return httpx.Response(500, text="server error")
            if patch_calls == 2:
                return httpx.Response(401, text="expired token")
            return httpx.Response(200, json={"id": "fid_retry"})
        return httpx.Response(404)

    sleep_delays: list[float] = []
    real_sleep = asyncio.sleep

    async def spy_sleep(delay: float) -> None:
        sleep_delays.append(delay)
        await real_sleep(0)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        backend = DriveStorageBackend(
            file_path=log_path,
            client_id="cid",
            client_secret="csec",
            refresh_token="rtok",
            file_id="fid_retry",
            debounce_seconds=30.0,
            client=client,
            max_retries=3,
            backoff_base=1.0,
        )

        with patch("app.storage.drive.asyncio.sleep", side_effect=spy_sleep):
            st = await backend.sync_now()
        await backend.shutdown()

    assert st.last_sync_status == "ok"
    assert patch_calls == 3
    assert token_calls == 2  # Refreshed again after 401
    assert sleep_delays == [1.0, 2.0]


async def test_drive_never_crashes_on_403_or_timeout_and_emits_event(
    tmp_path: Path,
) -> None:
    log_path = tmp_path / "bridge_log.jsonl"
    log_path.write_text('{"id":"err"}\n', encoding="utf-8")

    event_bus = MagicMock()
    event_bus.emit = AsyncMock()

    def handler_403(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://oauth2.googleapis.com/token":
            return httpx.Response(200, json={"access_token": "tok_err", "expires_in": 3600})
        return httpx.Response(403, text="forbidden")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_403)) as client:
        backend = DriveStorageBackend(
            file_path=log_path,
            client_id="cid",
            client_secret="csec",
            refresh_token="rtok",
            file_id="fid_err",
            debounce_seconds=30.0,
            event_bus=event_bus,
            client=client,
            max_retries=2,
            backoff_base=0.005,
        )
        st = await backend.sync_now()
        assert st.last_sync_status == "error"
        assert st.dirty is True
        assert st.last_error is not None
        assert "403" in st.last_error
        event_bus.emit.assert_awaited()
        call_args = event_bus.emit.call_args[0]
        assert call_args[0] == "storage_sync_error"

    def handler_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_timeout)) as client:
        backend2 = DriveStorageBackend(
            file_path=log_path,
            client_id="cid",
            client_secret="csec",
            refresh_token="rtok",
            file_id="fid_timeout",
            debounce_seconds=30.0,
            event_bus=event_bus,
            client=client,
            max_retries=1,
            backoff_base=0.005,
        )
        st2 = await backend2.sync_now()
        assert st2.last_sync_status == "error"
        assert "timed out" in (st2.last_error or "")


async def test_drive_shutdown_flushes_pending_dirty_state(tmp_path: Path) -> None:
    log_path = tmp_path / "bridge_log.jsonl"
    log_path.write_bytes(b'{"id":"flush"}\n')

    uploaded: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://oauth2.googleapis.com/token":
            return httpx.Response(200, json={"access_token": "tok_flush", "expires_in": 3600})
        if request.method == "PATCH":
            uploaded.append(request.content)
            return httpx.Response(200, json={"id": "fid_flush"})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        backend = DriveStorageBackend(
            file_path=log_path,
            client_id="cid",
            client_secret="csec",
            refresh_token="rtok",
            file_id="fid_flush",
            debounce_seconds=30.0,
            client=client,
            backoff_base=0.005,
        )
        backend.notify_dirty()
        assert backend.status().dirty is True
        await backend.shutdown()

    assert len(uploaded) == 1
    assert uploaded[0] == b'{"id":"flush"}\n'
    assert backend.status().dirty is False
    assert backend.status().last_sync_status == "ok"


async def test_s3_backend_and_factory(tmp_path: Path) -> None:
    log_path = tmp_path / "bridge_log.jsonl"
    log_path.write_text('{"id":"s3"}\n', encoding="utf-8")

    mock_s3 = MagicMock()
    s3_backend = S3StorageBackend(
        file_path=log_path,
        bucket="my-bucket",
        key="logs/bridge.jsonl",
        s3_client=mock_s3,
        backoff_base=0.005,
    )
    st = await s3_backend.sync_now()
    assert st.last_sync_status == "ok"
    assert st.target_url == "s3://my-bucket/logs/bridge.jsonl"
    mock_s3.put_object.assert_called_once()
    await s3_backend.shutdown()

    # Factory tests
    local_cfg = SimpleNamespace(STORAGE_BACKEND="local", DRIVE_SYNC_SECONDS=30)
    assert isinstance(create_storage_backend(local_cfg, log_path), LocalStorageBackend)

    incomplete_drive_cfg = SimpleNamespace(
        STORAGE_BACKEND="drive",
        DRIVE_SYNC_SECONDS=30,
        GOOGLE_CLIENT_ID="",
        GOOGLE_CLIENT_SECRET="",
        GOOGLE_REFRESH_TOKEN="",
        DRIVE_FILE_ID="",
    )
    assert isinstance(
        create_storage_backend(incomplete_drive_cfg, log_path), LocalStorageBackend
    )

    complete_drive_cfg = SimpleNamespace(
        STORAGE_BACKEND="drive",
        DRIVE_SYNC_SECONDS=15,
        GOOGLE_CLIENT_ID="cid",
        GOOGLE_CLIENT_SECRET="csec",
        GOOGLE_REFRESH_TOKEN="rtok",
        DRIVE_FILE_ID="fid",
    )
    drive_b = create_storage_backend(complete_drive_cfg, log_path)
    assert isinstance(drive_b, DriveStorageBackend)
    await drive_b.shutdown()

    s3_cfg = SimpleNamespace(
        STORAGE_BACKEND="s3",
        DRIVE_SYNC_SECONDS=10,
        S3_BUCKET="bkt",
        S3_KEY="k.jsonl",
        S3_REGION="us-west-2",
    )
    s3_b = create_storage_backend(s3_cfg, log_path)
    assert isinstance(s3_b, S3StorageBackend)
    await s3_b.shutdown()


async def test_drive_sync_now_and_shutdown_do_not_cancel_inflight_upload(
    tmp_path: Path,
) -> None:
    log_path = tmp_path / "bridge_log.jsonl"
    log_path.write_bytes(b'{"id":"inflight"}\n')

    upload_started = asyncio.Event()
    allow_finish = asyncio.Event()
    cancelled_in_flight = False
    patch_calls = 0

    backend = DriveStorageBackend(
        file_path=log_path,
        client_id="cid",
        client_secret="csec",
        refresh_token="rtok",
        file_id="fid_inflight",
        debounce_seconds=0.02,
        backoff_base=0.005,
    )

    async def slow_upload(payload: bytes, timeout_seconds: float | None = None) -> None:
        nonlocal cancelled_in_flight, patch_calls
        patch_calls += 1
        if patch_calls == 1:
            upload_started.set()
            try:
                await allow_finish.wait()
            except asyncio.CancelledError:
                cancelled_in_flight = True
                raise

    with patch.object(backend, "_upload_once", side_effect=slow_upload):
        backend.notify_dirty()
        await asyncio.wait_for(upload_started.wait(), timeout=1.0)

        # Calling sync_now() while first upload is mid-flight must NOT cancel it
        sync_task = asyncio.create_task(backend.sync_now())
        await asyncio.sleep(0.02)
        assert not cancelled_in_flight

        allow_finish.set()
        st = await sync_task
        assert st.last_sync_status == "ok"
        assert not cancelled_in_flight
        await backend.shutdown()


async def test_drive_shutdown_single_attempt_closes_owned_client_and_post_shutdown_sync(
    tmp_path: Path,
) -> None:
    log_path = tmp_path / "bridge_log.jsonl"
    log_path.write_bytes(b'{"id":"shutdown_bound"}\n')

    patch_attempts = 0
    seen_timeouts: list[float | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal patch_attempts
        if str(request.url) == "https://oauth2.googleapis.com/token":
            return httpx.Response(200, json={"access_token": "tok_sd", "expires_in": 3600})
        if request.method == "PATCH":
            patch_attempts += 1
            seen_timeouts.append(request.extensions.get("timeout", {}).get("read"))
            if patch_attempts == 1:
                return httpx.Response(500, text="transient")
            return httpx.Response(200, json={"id": "fid_sd"})
        return httpx.Response(404)

    backend = DriveStorageBackend(
        file_path=log_path,
        client_id="cid",
        client_secret="csec",
        refresh_token="rtok",
        file_id="fid_sd",
        debounce_seconds=30.0,
        max_retries=3,
        backoff_base=0.005,
    )
    # Inject MockTransport on owned client
    backend._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    backend._owns_client = True

    backend.notify_dirty()
    await backend.shutdown()

    # Shutdown flush is single-attempt (no 3x retries) with 5s timeout, and closes owned client
    assert patch_attempts == 1
    assert seen_timeouts == [5.0]
    assert backend._closed is True
    assert backend._client is None
    assert backend.status().last_sync_status == "error"

    # Calling sync_now() after shutdown uses a temporary client (no leak) and succeeds
    temp_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with patch("app.storage.drive.httpx.AsyncClient", return_value=temp_client):
        st = await backend.sync_now()
        assert st.last_sync_status == "ok"
        assert temp_client.is_closed is True


async def test_drive_coordinates_reads_with_logstore_file_lock(tmp_path: Path) -> None:
    from app.storage.logstore import LogStore

    log_path = tmp_path / "bridge_log.jsonl"
    store = LogStore(log_path)
    assert isinstance(store.file_lock, type(store._file_lock))

    uploaded: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://oauth2.googleapis.com/token":
            return httpx.Response(200, json={"access_token": "tok_lock", "expires_in": 3600})
        if request.method == "PATCH":
            uploaded.append(request.content)
            return httpx.Response(200, json={"id": "fid_lock"})
        return httpx.Response(404)

    cfg = SimpleNamespace(
        STORAGE_BACKEND="drive",
        DRIVE_SYNC_SECONDS=30,
        GOOGLE_CLIENT_ID="cid",
        GOOGLE_CLIENT_SECRET="csec",
        GOOGLE_REFRESH_TOKEN="rtok",
        DRIVE_FILE_ID="fid_lock",
    )
    backend = create_storage_backend(cfg, log_path, file_lock=store.file_lock)
    assert isinstance(backend, DriveStorageBackend)
    assert backend._file_lock is store.file_lock

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        backend._client = client
        backend._owns_client = False

        # Hold store.file_lock while simulating a write; sync_now must wait for lock release
        store.file_lock.acquire()
        try:
            log_path.write_bytes(b'{"id":"locked"}\n')
            sync_task = asyncio.create_task(backend.sync_now())
            await asyncio.sleep(0.02)
            assert uploaded == []
        finally:
            store.file_lock.release()

        st = await sync_task
        assert st.last_sync_status == "ok"
        assert uploaded == [b'{"id":"locked"}\n']
        await backend.shutdown()
