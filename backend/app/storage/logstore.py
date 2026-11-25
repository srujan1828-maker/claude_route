"""JSONL append-only LogStore with secret redaction, search, stats, and export."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import threading
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from app.models import LogRecord
from app.storage.drive import StorageBackend
from app.storage.redaction import redact_obj, redact_secrets

logger = logging.getLogger(__name__)


def _parse_buckets(ts: str) -> tuple[str, str]:
    """Extract UTC hourly and daily bucket keys from an ISO timestamp string."""
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone(UTC)
        return dt.strftime("%Y-%m-%dT%H:00"), dt.strftime("%Y-%m-%d")
    except ValueError:
        day = ts[:10] if len(ts) >= 10 else "unknown"
        hour = f"{ts[:13]}:00" if len(ts) >= 13 else day
        return hour, day


def _matches_query(record: LogRecord, needle: str) -> bool:
    """Case-insensitive substring match across key LogRecord fields and tool names."""
    if needle in record.id.lower():
        return True
    if needle in record.request.last_user_text.lower():
        return True
    if needle in record.reply_text.lower():
        return True
    if record.error and needle in record.error.lower():
        return True
    for tc in record.tool_calls:
        if isinstance(tc, dict):
            name = str(tc.get("name", ""))
            if needle in name.lower():
                return True
    return False


def _markdown_fence(text: str, lang: str = "") -> str:
    """Wrap text in a backtick fence longer than any consecutive backtick run in text."""
    max_run = max((len(m.group(0)) for m in re.finditer(r"`+", text)), default=0)
    fence = "`" * max(4, max_run + 1)
    return f"{fence}{lang}\n{text}\n{fence}"


class LogStore:
    """Append-only JSONL log store with redaction, querying, aggregation, and export."""

    def __init__(
        self,
        log_path: Path,
        storage_backend: StorageBackend | None = None,
    ) -> None:
        self.log_path = Path(log_path)
        self._storage_backend = storage_backend
        self._lock = asyncio.Lock()
        self._file_lock = threading.Lock()

    def set_storage_backend(self, backend: StorageBackend) -> None:
        """Attach or replace the storage synchronization backend."""
        self._storage_backend = backend

    @property
    def file_lock(self) -> threading.Lock:
        """Return the lock serializing disk reads and appends for this log file."""
        return self._file_lock

    @staticmethod
    def _redact_record(record: LogRecord) -> LogRecord:
        redacted_request = record.request.model_copy(
            update={"last_user_text": redact_secrets(record.request.last_user_text)}
        )
        return record.model_copy(
            update={
                "model": redact_secrets(record.model),
                "request": redacted_request,
                "full_prompt": (
                    redact_secrets(record.full_prompt)
                    if record.full_prompt is not None
                    else None
                ),
                "reply_text": redact_secrets(record.reply_text),
                "error": redact_secrets(record.error) if record.error is not None else None,
                "tool_calls": redact_obj(record.tool_calls),
            }
        )

    def _append_line_sync(self, line: str) -> None:
        with self._file_lock:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())

    async def append(self, record: LogRecord) -> None:
        """Redact sensitive data and atomically append one compact JSON line."""
        redacted = self._redact_record(record)
        line = (
            json.dumps(
                redacted.model_dump(mode="json"),
                ensure_ascii=False,
                separators=(",", ":"),
            )
            + "\n"
        )

        async with self._lock:
            await asyncio.to_thread(self._append_line_sync, line)

        if self._storage_backend is not None:
            try:
                self._storage_backend.notify_dirty()
            except Exception:
                logger.warning("Failed to notify storage backend", exc_info=True)

    def _read_records(self) -> list[LogRecord]:
        """Read all valid LogRecords in file order, skipping malformed lines."""
        with self._file_lock:
            if not self.log_path.exists():
                return []

            records: list[LogRecord] = []
            with self.log_path.open("r", encoding="utf-8", errors="replace") as fh:
                for line_no, raw_line in enumerate(fh, start=1):
                    stripped = raw_line.strip()
                    if not stripped:
                        continue
                    try:
                        records.append(LogRecord.model_validate_json(stripped))
                    except Exception as exc:
                        logger.warning(
                            "Skipping malformed log line %d in %s: %s",
                            line_no,
                            self.log_path,
                            exc,
                        )
            return records

    def query(
        self,
        limit: int = 50,
        cursor: str | None = None,
        status: str | None = None,
        q: str | None = None,
    ) -> dict[str, Any]:
        """Query records newest-first with optional status filter, search, and cursor."""
        bounded_limit = max(1, min(limit, 500))
        records = list(reversed(self._read_records()))

        if status:
            records = [r for r in records if r.status == status]
        if q:
            needle = q.strip().lower()
            if needle:
                records = [r for r in records if _matches_query(r, needle)]

        total = len(records)
        offset = 0
        if cursor:
            match_idx = next(
                (idx for idx, rec in enumerate(records) if rec.id == cursor),
                None,
            )
            if match_idx is not None:
                offset = match_idx + 1
            elif cursor.isdigit():
                offset = int(cursor)
            else:
                offset = total

        page = records[offset : offset + bounded_limit]
        has_more = (offset + len(page)) < total
        next_cursor = page[-1].id if (has_more and page) else None

        return {
            "items": [r.model_dump(mode="json") for r in page],
            "next_cursor": next_cursor,
            "total": total,
        }

    def get(self, record_id: str) -> LogRecord | None:
        """Return a single LogRecord by ID, or None if not found."""
        for record in reversed(self._read_records()):
            if record.id == record_id:
                return record
        return None

    def stats(self) -> dict[str, Any]:
        """Compute aggregate request, latency, token, time-bucket, and tool statistics."""
        records = self._read_records()
        total = len(records)
        success_count = sum(1 for r in records if r.status == "done")
        failed_count = sum(1 for r in records if r.status == "failed")
        cancelled_count = sum(1 for r in records if r.status == "cancelled")
        success_rate = round(success_count / total, 4) if total > 0 else 0.0

        latencies = [r.latency_ms for r in records]
        if latencies:
            avg_latency_ms = round(sum(latencies) / len(latencies), 2)
            sorted_lat = sorted(latencies)
            p95_idx = min(len(sorted_lat) - 1, math.ceil(0.95 * len(sorted_lat)) - 1)
            p95_latency_ms = float(sorted_lat[p95_idx])
        else:
            avg_latency_ms = 0.0
            p95_latency_ms = 0.0

        total_input = sum(int(r.tokens_est.get("input", 0)) for r in records)
        total_output = sum(int(r.tokens_est.get("output", 0)) for r in records)

        hourly_map: dict[str, dict[str, int]] = defaultdict(lambda: {"count": 0, "errors": 0})
        daily_map: dict[str, dict[str, int]] = defaultdict(lambda: {"count": 0, "errors": 0})
        tool_counter: Counter[str] = Counter()

        for rec in records:
            hour_key, day_key = _parse_buckets(rec.ts)
            hourly_map[hour_key]["count"] += 1
            daily_map[day_key]["count"] += 1
            if rec.status == "failed":
                hourly_map[hour_key]["errors"] += 1
                daily_map[day_key]["errors"] += 1

            for tc in rec.tool_calls:
                if isinstance(tc, dict):
                    name = tc.get("name")
                    if name:
                        tool_counter[str(name)] += 1

        hourly = [
            {"bucket": bucket, "count": vals["count"], "errors": vals["errors"]}
            for bucket, vals in sorted(hourly_map.items())
        ]
        daily = [
            {"bucket": bucket, "count": vals["count"], "errors": vals["errors"]}
            for bucket, vals in sorted(daily_map.items())
        ]
        tool_counts = [
            {"name": name, "count": count}
            for name, count in sorted(tool_counter.items(), key=lambda kv: (-kv[1], kv[0]))
        ]

        return {
            "total_requests": total,
            "success_count": success_count,
            "failed_count": failed_count,
            "cancelled_count": cancelled_count,
            "success_rate": success_rate,
            "avg_latency_ms": avg_latency_ms,
            "p95_latency_ms": p95_latency_ms,
            "total_tokens_est": {"input": total_input, "output": total_output},
            "hourly": hourly,
            "daily": daily,
            "tool_counts": tool_counts,
        }

    def export(self, fmt: Literal["md", "jsonl", "json"]) -> tuple[str, str]:
        """Export log records in Markdown, JSONL, or JSON format as (content, media_type)."""
        records = self._read_records()

        if fmt == "jsonl":
            lines = [
                json.dumps(
                    r.model_dump(mode="json"),
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                for r in records
            ]
            content = ("\n".join(lines) + "\n") if lines else ""
            return content, "application/x-ndjson"

        if fmt == "json":
            content = json.dumps(
                [r.model_dump(mode="json") for r in records],
                ensure_ascii=False,
                indent=2,
            )
            return content, "application/json"

        if fmt == "md":
            parts: list[str] = [
                "# WebChat Bridge Request Log",
                "",
                f"Total records: {len(records)}",
                "",
            ]
            for rec in records:
                parts.append(f"## {rec.ts} — `{rec.id}` ({rec.status})")
                parts.append("")
                parts.append(
                    f"- **Model:** `{rec.model}` | **Latency:** {rec.latency_ms} ms | "
                    f"**Stop Reason:** `{rec.stop_reason}`"
                )
                parts.append(
                    f"- **Tokens (est):** in={rec.tokens_est.get('input', 0)}, "
                    f"out={rec.tokens_est.get('output', 0)}"
                )
                if rec.request.last_user_text:
                    parts.append("")
                    parts.append("**User Request:**")
                    parts.append("")
                    parts.append(_markdown_fence(rec.request.last_user_text, "text"))
                if rec.tool_calls:
                    parts.append("")
                    parts.append("**Tool Calls:**")
                    parts.append("")
                    parts.append(
                        _markdown_fence(
                            json.dumps(rec.tool_calls, ensure_ascii=False, indent=2),
                            "json",
                        )
                    )
                if rec.reply_text:
                    parts.append("")
                    parts.append("**Assistant Reply:**")
                    parts.append("")
                    parts.append(_markdown_fence(rec.reply_text, "text"))
                if rec.error:
                    parts.append("")
                    parts.append(f"**Error:** `{rec.error}`")
                parts.append("")
            return "\n".join(parts), "text/markdown"

        raise ValueError(f"Unsupported export format: {fmt}")
