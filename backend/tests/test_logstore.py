"""Unit tests for secret redaction and LogStore."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.models import LogRecord, RequestSummary
from app.storage.logstore import LogStore
from app.storage.redaction import redact_obj, redact_secrets


def _make_record(
    rec_id: str = "req_1",
    ts: str = "2026-11-24T10:15:00Z",
    status: str = "done",
    latency_ms: int = 120,
    last_user_text: str = "hello",
    full_prompt: str | None = None,
    reply_text: str = "world",
    error: str | None = None,
    tool_calls: list[dict] | None = None,
    tokens_in: int = 10,
    tokens_out: int = 20,
) -> LogRecord:
    return LogRecord(
        id=rec_id,
        ts=ts,
        client_ip_hash="abcd1234abcd1234",
        model="web-bridge",
        request=RequestSummary(
            system_chars=50,
            n_messages=1,
            n_tools=len(tool_calls or []),
            last_user_text=last_user_text,
        ),
        prompt_chars=100,
        full_prompt=full_prompt,
        reply_text=reply_text,
        tool_calls=tool_calls or [],
        stop_reason="tool_use" if tool_calls else "end_turn",
        tokens_est={"input": tokens_in, "output": tokens_out},
        latency_ms=latency_ms,
        status=status,  # type: ignore[arg-type]
        error=error,
    )


def test_redact_secrets_all_patterns() -> None:
    samples = [
        ("sk-proj-1234567890abcdef", "sk-proj-1234567890abcdef"),
        ("sk-ant-api03-abcdef1234567890", "sk-ant-api03-abcdef1234567890"),
        ("sk-bridge-abcdefgh1234", "sk-bridge-abcdefgh1234"),
        ("AIzaSyD1234567890abcdefghijk", "AIzaSyD1234567890abcdefghijk"),
        ("ghp_1234567890abcdef12345678", "ghp_1234567890abcdef12345678"),
        ("github_pat_1234567890_abcdefghij", "github_pat_1234567890_abcdefghij"),
        ("xoxb-1234567890-abcdef", "xoxb-1234567890-abcdef"),
        ("xoxp-1234567890-abcdef", "xoxp-1234567890-abcdef"),
        ("AKIAIOSFODNN7EXAMPLE", "AKIAIOSFODNN7EXAMPLE"),
    ]
    for raw, secret in samples:
        out = redact_secrets(f"leak: {raw} end")
        assert secret not in out
        assert "[REDACTED]" in out

    header_out = redact_secrets(
        'Authorization: Bearer my_super_secret_jwt_token_12345\n'
        'x-api-key: top_secret_api_key_val\n'
        'Bearer standalone_token_1234567890'
    )
    assert "my_super_secret_jwt_token_12345" not in header_out
    assert "top_secret_api_key_val" not in header_out
    assert "standalone_token_1234567890" not in header_out
    assert "Authorization: Bearer [REDACTED]" in header_out
    assert "x-api-key: [REDACTED]" in header_out
    assert "Bearer [REDACTED]" in header_out

    env_text = (
        'OPENAI_API_KEY="supersecret1"\n'
        "DB_PASSWORD='supersecret2'\r\n"
        "SERVICE_TOKEN=plainsecret3\n"
        "inline config: ADMIN_API_KEY=myinlineSecret999; export AUTH_TOKEN='tok with spaces'\n"
        "APP_ENV=production\n"
    )
    env_out = redact_secrets(env_text)
    assert "supersecret1" not in env_out
    assert "supersecret2" not in env_out
    assert "plainsecret3" not in env_out
    assert "myinlineSecret999" not in env_out
    assert "tok with spaces" not in env_out
    assert "OPENAI_API_KEY=[REDACTED]" in env_out
    assert "DB_PASSWORD=[REDACTED]" in env_out
    assert "SERVICE_TOKEN=[REDACTED]" in env_out
    assert "ADMIN_API_KEY=[REDACTED]" in env_out
    assert "export AUTH_TOKEN=[REDACTED]" in env_out
    assert "APP_ENV=production" in env_out

    # Lowercase Python/JS code must NOT false-positive, while quoted JSON headers must redact
    code_sample = 'key = item[0]\npass = True\ntoken = get_val()\n'
    assert redact_secrets(code_sample) == code_sample

    json_headers = '{"X-API-Key": "json_secret_abc", "Authorization": "Bearer json_bearer_xyz"}'
    json_out = redact_secrets(json_headers)
    assert "json_secret_abc" not in json_out
    assert "json_bearer_xyz" not in json_out
    assert '"X-API-Key": "[REDACTED]"' in json_out
    assert '"Authorization": "[REDACTED]"' in json_out


def test_redact_none_and_nested_obj() -> None:
    assert redact_secrets("") == ""
    assert redact_secrets(None) == ""
    assert redact_obj(None) is None

    payload = {
        "name": "bash",
        "input": {
            "command": "curl -H 'x-api-key: secret123' https://example.com",
            "items": ["ghp_1234567890abcdef", 42, None],
            "tuple": ("AKIAIOSFODNN7EXAMPLE", True),
        },
    }
    redacted = redact_obj(payload)
    assert "secret123" not in redacted["input"]["command"]
    assert "ghp_1234567890abcdef" not in redacted["input"]["items"][0]
    assert redacted["input"]["items"][1] == 42
    assert redacted["input"]["items"][2] is None
    assert redacted["input"]["tuple"] == ("[REDACTED]", True)


async def test_logstore_append_redacts_preserves_unicode_and_notifies_backend(
    tmp_path: Path,
) -> None:
    log_path = tmp_path / "nested" / "bridge_log.jsonl"
    backend = MagicMock()
    backend.notify_dirty.side_effect = RuntimeError("backend notification failed")

    store = LogStore(log_path, storage_backend=backend)
    rec = _make_record(
        rec_id="req_uni",
        last_user_text="こんにちは sk-ant-secretkey123456",
        full_prompt="OPENAI_API_KEY=sk-1234567890abcdef\nUser: hi",
        reply_text="Done with xoxb-1234567890-secret",
        error="Header Authorization: Bearer tok1234567890abcdef",
        tool_calls=[
            {
                "type": "tool_use",
                "id": "toolu_1",
                "name": "bash",
                "input": {"cmd": "echo AKIAIOSFODNN7EXAMPLE"},
            }
        ],
    ).model_copy(update={"model": "sk-ant-api03-MODELSECRET9876543210"})

    await store.append(rec)

    backend.notify_dirty.assert_called_once()
    raw = log_path.read_text(encoding="utf-8")
    lines = raw.splitlines()
    assert len(lines) == 1
    assert "こんにちは" in lines[0]
    assert "MODELSECRET9876543210" not in lines[0]
    assert "sk-ant-secretkey123456" not in lines[0]
    assert "sk-1234567890abcdef" not in lines[0]
    assert "xoxb-1234567890-secret" not in lines[0]
    assert "tok1234567890abcdef" not in lines[0]
    assert "AKIAIOSFODNN7EXAMPLE" not in lines[0]

    loaded = store.get("req_uni")
    assert loaded is not None
    assert loaded.id == "req_uni"
    assert "こんにちは" in loaded.request.last_user_text


async def test_logstore_concurrent_appends(tmp_path: Path) -> None:
    log_path = tmp_path / "bridge_log.jsonl"
    store = LogStore(log_path)

    await asyncio.gather(
        *(store.append(_make_record(rec_id=f"req_{i}")) for i in range(25))
    )

    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 25
    assert store.query(limit=50)["total"] == 25


async def test_logstore_malformed_line_resilience(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    log_path = tmp_path / "bridge_log.jsonl"
    store = LogStore(log_path)

    assert store.query()["total"] == 0
    assert store.get("missing") is None

    await store.append(_make_record(rec_id="req_1", last_user_text="first"))
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write('{"id":"broken", "truncated": \n')
        fh.write("\n")
    await store.append(_make_record(rec_id="req_2", last_user_text="second"))

    with caplog.at_level(logging.WARNING):
        res = store.query()

    assert res["total"] == 2
    assert [item["id"] for item in res["items"]] == ["req_2", "req_1"]
    assert any("Skipping malformed log line" in msg for msg in caplog.messages)


async def test_logstore_query_filter_search_and_pagination(tmp_path: Path) -> None:
    log_path = tmp_path / "bridge_log.jsonl"
    store = LogStore(log_path)

    records = [
        _make_record(rec_id="req_1", status="done", last_user_text="fix alpha"),
        _make_record(rec_id="req_2", status="failed", error="timeout error", last_user_text="beta"),
        _make_record(
            rec_id="req_3",
            status="done",
            last_user_text="gamma",
            tool_calls=[{"name": "read_file", "input": {}}],
        ),
        _make_record(rec_id="req_4", status="done", reply_text="checked alpha output"),
        _make_record(rec_id="req_5", status="cancelled", last_user_text="delta"),
    ]
    for rec in records:
        await store.append(rec)

    page1 = store.query(limit=2)
    assert page1["total"] == 5
    assert [i["id"] for i in page1["items"]] == ["req_5", "req_4"]
    assert page1["next_cursor"] == "req_4"

    # Append a new record concurrently before fetching page 2; record ID cursor prevents drift
    await store.append(_make_record(rec_id="req_6", status="done", last_user_text="concurrent"))

    page2 = store.query(limit=2, cursor=page1["next_cursor"])
    assert [i["id"] for i in page2["items"]] == ["req_3", "req_2"]
    assert page2["next_cursor"] == "req_2"

    page3 = store.query(limit=2, cursor=page2["next_cursor"])
    assert [i["id"] for i in page3["items"]] == ["req_1"]
    assert page3["next_cursor"] is None

    # Numeric offset cursor still works as fallback
    by_offset_cursor = store.query(limit=2, cursor="2")
    assert [i["id"] for i in by_offset_cursor["items"]] == ["req_4", "req_3"]

    # Status filter
    failed_only = store.query(status="failed")
    assert failed_only["total"] == 1
    assert failed_only["items"][0]["id"] == "req_2"

    # Substring search across user text, reply text, error, tool name, and id
    assert [i["id"] for i in store.query(q="ALPHA")["items"]] == ["req_4", "req_1"]
    assert [i["id"] for i in store.query(q="read_file")["items"]] == ["req_3"]
    assert [i["id"] for i in store.query(q="timeout")["items"]] == ["req_2"]
    assert [i["id"] for i in store.query(q="req_5")["items"]] == ["req_5"]


async def test_logstore_stats_p95_buckets_and_tool_counts(tmp_path: Path) -> None:
    log_path = tmp_path / "bridge_log.jsonl"
    store = LogStore(log_path)

    empty_stats = store.stats()
    assert empty_stats["total_requests"] == 0
    assert empty_stats["p95_latency_ms"] == 0.0
    assert empty_stats["tool_counts"] == []

    for i in range(1, 21):
        status = "done"
        tools = []
        if i == 19:
            status = "failed"
        elif i == 20:
            status = "cancelled"
        if i % 2 == 0:
            tools.append({"name": "bash"})
        if i % 5 == 0:
            tools.append({"name": "read_file"})

        ts = "2026-11-24T10:05:00Z" if i <= 15 else "2026-11-25T11:30:00Z"
        await store.append(
            _make_record(
                rec_id=f"req_{i}",
                ts=ts,
                status=status,
                latency_ms=i * 100,
                tool_calls=tools,
                tokens_in=10,
                tokens_out=20,
            )
        )

    stats = store.stats()
    assert stats["total_requests"] == 20
    assert stats["success_count"] == 18
    assert stats["failed_count"] == 1
    assert stats["cancelled_count"] == 1
    assert stats["success_rate"] == 0.9
    assert stats["avg_latency_ms"] == 1050.0
    assert stats["p95_latency_ms"] == 1900.0
    assert stats["total_tokens_est"] == {"input": 200, "output": 400}

    assert stats["hourly"] == [
        {"bucket": "2026-11-24T10:00", "count": 15, "errors": 0},
        {"bucket": "2026-11-25T11:00", "count": 5, "errors": 1},
    ]
    assert stats["daily"] == [
        {"bucket": "2026-11-24", "count": 15, "errors": 0},
        {"bucket": "2026-11-25", "count": 5, "errors": 1},
    ]
    assert stats["tool_counts"] == [
        {"name": "bash", "count": 10},
        {"name": "read_file", "count": 4},
    ]


async def test_logstore_export_formats(tmp_path: Path) -> None:
    log_path = tmp_path / "bridge_log.jsonl"
    store = LogStore(log_path)

    await store.append(
        _make_record(
            rec_id="req_exp",
            last_user_text="Explain async",
            reply_text="Async uses an event loop.",
            tool_calls=[{"name": "search", "input": {"q": "async"}}],
        )
    )

    jsonl_body, jsonl_type = store.export("jsonl")
    assert jsonl_type == "application/x-ndjson"
    assert len(jsonl_body.strip().splitlines()) == 1
    assert json.loads(jsonl_body)["id"] == "req_exp"

    json_body, json_type = store.export("json")
    assert json_type == "application/json"
    parsed = json.loads(json_body)
    assert isinstance(parsed, list)
    assert parsed[0]["id"] == "req_exp"

    md_body, md_type = store.export("md")
    assert md_type == "text/markdown"
    assert "# WebChat Bridge Request Log" in md_body
    assert "req_exp" in md_body
    assert "Explain async" in md_body

    with pytest.raises(ValueError):
        store.export("csv")  # type: ignore[arg-type]


async def test_logstore_export_md_dynamic_fences(tmp_path: Path) -> None:
    log_path = tmp_path / "bridge_log.jsonl"
    store = LogStore(log_path)

    await store.append(
        _make_record(
            rec_id="req_fence",
            last_user_text="Here is code:\n```python\nprint('hi')\n```",
            reply_text="Even four backticks:\n````md\nnested\n````\nDone.",
        )
    )

    md_body, _ = store.export("md")
    assert "````text\nHere is code:\n```python\nprint('hi')\n```\n````" in md_body
    assert "`````text\nEven four backticks:\n````md\nnested\n````\nDone.\n`````" in md_body
