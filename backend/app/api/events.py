"""In-memory event bus and SSE streaming endpoint for /admin/events."""

from __future__ import annotations

import asyncio
import contextlib
from collections import deque
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse

from app.auth import require_admin_key
from app.models import BridgeEvent


class EventBus:
    """Async pub/sub event bus with a bounded recent-events ring buffer."""

    def __init__(self, maxlen: int = 200, subscriber_queue_size: int = 256) -> None:
        self._buffer: deque[BridgeEvent] = deque(maxlen=maxlen)
        self._subscribers: set[asyncio.Queue[BridgeEvent]] = set()
        self._subscriber_queue_size = subscriber_queue_size

    async def emit(self, event_type: str, data: dict[str, Any] | None = None) -> BridgeEvent:
        """Record an event in the ring buffer and broadcast to active subscribers."""
        event = BridgeEvent(
            id=f"evt_{uuid4().hex[:16]}",
            ts=datetime.now(UTC).isoformat(),
            type=event_type,
            data=data or {},
        )
        self._buffer.append(event)
        for queue in list(self._subscribers):
            if queue.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(event)
        return event

    def add_subscriber(self) -> asyncio.Queue[BridgeEvent]:
        """Register a subscriber queue immediately so no events are missed."""
        queue: asyncio.Queue[BridgeEvent] = asyncio.Queue(maxsize=self._subscriber_queue_size)
        self._subscribers.add(queue)
        return queue

    def remove_subscriber(self, queue: asyncio.Queue[BridgeEvent]) -> None:
        """Unregister a subscriber queue."""
        self._subscribers.discard(queue)

    async def subscribe(self) -> AsyncIterator[BridgeEvent]:
        """Yield live BridgeEvent instances until cancelled."""
        queue = self.add_subscriber()
        try:
            while True:
                event = await queue.get()
                yield event
        finally:
            self.remove_subscriber(queue)

    def recent(self, limit: int = 50) -> list[BridgeEvent]:
        """Return up to `limit` most recent events in chronological order."""
        if limit <= 0:
            return []
        return list(self._buffer)[-limit:]


router = APIRouter(prefix="/admin", tags=["admin"])


def _format_sse(event: BridgeEvent) -> str:
    return f"event: bridge_event\nid: {event.id}\ndata: {event.model_dump_json()}\n\n"


@router.get("/events", dependencies=[Depends(require_admin_key)])
async def stream_events(
    request: Request,
    replay: bool = Query(default=True),
) -> StreamingResponse:
    """Stream recent and live BridgeEvent records over Server-Sent Events."""
    event_bus: EventBus = request.app.state.event_bus
    keepalive_seconds = float(getattr(request.app.state, "sse_keepalive_seconds", 15.0))

    async def event_generator() -> AsyncIterator[str]:
        seen_ids: set[str] = set()
        queue: asyncio.Queue[BridgeEvent] | None = None
        try:
            queue = event_bus.add_subscriber()
            if replay:
                for event in event_bus.recent(limit=20):
                    seen_ids.add(event.id)
                    yield _format_sse(event)

            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=keepalive_seconds)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if event.id in seen_ids:
                    seen_ids.discard(event.id)
                    continue
                yield _format_sse(event)
        except asyncio.CancelledError:
            raise
        finally:
            if queue is not None:
                event_bus.remove_subscriber(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
