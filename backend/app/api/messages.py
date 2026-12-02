"""Anthropic-compatible /v1/* HTTP and SSE endpoints."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app.bridge.prompt_builder import build_prompt
from app.models import CountTokensRequest, MessagesRequest

try:
    from app.storage.redaction import redact_secrets
except ImportError:  # pragma: no cover

    def redact_secrets(text: str | None) -> str:
        return text or ""

try:
    from app.auth import anthropic_error, require_agent_key
except ImportError:  # pragma: no cover - fallback when auth.py is not yet present

    def anthropic_error(status_code: int, error_type: str, message: str) -> JSONResponse:
        return JSONResponse(
            status_code=status_code,
            content={"type": "error", "error": {"type": error_type, "message": message}},
        )

    async def require_agent_key(request: Request) -> str:
        raise HTTPException(status_code=401, detail="Auth module not initialized")


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1", tags=["messages"])

_WEB_BRIDGE_MODEL: dict[str, Any] = {
    "id": "web-bridge",
    "type": "model",
    "display_name": "WebChat Bridge",
    "created_at": "2025-01-01T00:00:00Z",
}

_MODELS_RESPONSE: dict[str, Any] = {
    "data": [_WEB_BRIDGE_MODEL],
    "has_more": False,
    "first_id": "web-bridge",
    "last_id": "web-bridge",
}


def _client_ip_hash(request: Request) -> str:
    """Compute a privacy-preserving 16-char sha256 prefix of the client IP."""
    host = request.client.host if request.client and request.client.host else "unknown"
    return hashlib.sha256(host.encode("utf-8")).hexdigest()[:16]


def _get_prompt_limits(request: Request) -> tuple[int, int]:
    """Read (max_tool_result_chars, max_prompt_chars) from runtime_config if available."""
    runtime_cfg_mgr = getattr(request.app.state, "runtime_config", None)
    if runtime_cfg_mgr is not None:
        cfg = runtime_cfg_mgr.get()
        return (
            int(getattr(cfg, "max_tool_result_chars", 12000)),
            int(getattr(cfg, "max_prompt_chars", 48000)),
        )
    return 12000, 48000


def _map_execution_error(exc: Exception) -> JSONResponse:
    """Map job/driver/timeout exceptions to Anthropic error JSON responses."""
    exc_name = type(exc).__name__

    if exc_name in {"BridgePausedError", "QueueOverloadedError"}:
        msg = redact_secrets(str(exc)) or "WebChat Bridge is currently paused or overloaded."
        return anthropic_error(529, "overloaded_error", msg)

    if exc_name == "BrowserUnavailableError":
        msg = redact_secrets(str(exc)) or "WebChat browser session is unavailable."
        return anthropic_error(503, "overloaded_error", msg)

    if exc_name == "ProviderQuotaError":
        msg = redact_secrets(str(exc)) or "AI provider quota or rate limit exceeded."
        return anthropic_error(429, "rate_limit_error", msg)

    if exc_name == "ProviderAuthError":
        msg = redact_secrets(str(exc)) or "Upstream AI provider authentication failed."
        return anthropic_error(502, "api_error", msg)

    if exc_name == "ProviderConfigError":
        msg = redact_secrets(str(exc)) or "Upstream AI provider model or endpoint is unavailable."
        return anthropic_error(502, "api_error", msg)

    if exc_name == "ProviderTransientError":
        msg = redact_secrets(str(exc)) or "Upstream AI provider temporarily unavailable."
        return anthropic_error(503, "overloaded_error", msg)

    if isinstance(exc, TimeoutError) or exc_name == "TimeoutError":
        return anthropic_error(504, "api_error", "Timed out waiting for webchat response.")

    if exc_name == "JobCancelledError":
        return anthropic_error(500, "api_error", "Request was cancelled.")

    logger.exception("Unhandled error in /v1/messages")
    return anthropic_error(500, "api_error", "Internal server error.")


def _sse_event(event: str, payload: dict[str, Any]) -> str:
    """Format a single Anthropic Server-Sent Event frame."""
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _chunk_string(value: str, chunk_size: int = 64) -> list[str]:
    """Split a string into non-empty chunks (returning [''] if empty)."""
    if not value:
        return [""]
    return [value[i : i + chunk_size] for i in range(0, len(value), chunk_size)]


async def _stream_anthropic_message(
    msg_id: str,
    model: str,
    content_blocks: list[dict[str, Any]],
    stop_reason: str,
    input_tokens: int,
    output_tokens: int,
) -> AsyncIterator[str]:
    """Yield Anthropic Messages API SSE events for a completed reply."""
    yield _sse_event(
        "message_start",
        {
            "type": "message_start",
            "message": {
                "id": msg_id,
                "type": "message",
                "role": "assistant",
                "model": model,
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": input_tokens, "output_tokens": 0},
            },
        },
    )
    yield _sse_event("ping", {"type": "ping"})

    for index, block in enumerate(content_blocks):
        btype = block.get("type")
        if btype == "tool_use":
            yield _sse_event(
                "content_block_start",
                {
                    "type": "content_block_start",
                    "index": index,
                    "content_block": {
                        "type": "tool_use",
                        "id": block.get("id", ""),
                        "name": block.get("name", ""),
                        "input": {},
                    },
                },
            )
            serialized_input = json.dumps(block.get("input", {}), ensure_ascii=False)
            for partial in _chunk_string(serialized_input):
                yield _sse_event(
                    "content_block_delta",
                    {
                        "type": "content_block_delta",
                        "index": index,
                        "delta": {
                            "type": "input_json_delta",
                            "partial_json": partial,
                        },
                    },
                )
            yield _sse_event(
                "content_block_stop",
                {"type": "content_block_stop", "index": index},
            )
        else:
            text_val = str(block.get("text", ""))
            yield _sse_event(
                "content_block_start",
                {
                    "type": "content_block_start",
                    "index": index,
                    "content_block": {"type": "text", "text": ""},
                },
            )
            for chunk in _chunk_string(text_val):
                yield _sse_event(
                    "content_block_delta",
                    {
                        "type": "content_block_delta",
                        "index": index,
                        "delta": {
                            "type": "text_delta",
                            "text": chunk,
                        },
                    },
                )
            yield _sse_event(
                "content_block_stop",
                {"type": "content_block_stop", "index": index},
            )

    yield _sse_event(
        "message_delta",
        {
            "type": "message_delta",
            "delta": {
                "stop_reason": stop_reason,
                "stop_sequence": None,
            },
            "usage": {"output_tokens": output_tokens},
        },
    )
    yield _sse_event("message_stop", {"type": "message_stop"})


@router.get("/models", dependencies=[Depends(require_agent_key)])
async def list_models() -> dict[str, Any]:
    """Return available bridge model metadata in Anthropic /v1/models format."""
    return _MODELS_RESPONSE


@router.get("/models/{model_id}", dependencies=[Depends(require_agent_key)])
async def retrieve_model(model_id: str) -> Any:
    """Return metadata for a specific model ID or Anthropic 404 not_found_error."""
    if model_id == _WEB_BRIDGE_MODEL["id"]:
        return _WEB_BRIDGE_MODEL
    return anthropic_error(404, "not_found_error", f"Model '{model_id}' not found.")


@router.post("/messages/count_tokens", dependencies=[Depends(require_agent_key)])
async def count_tokens(request: Request, body: CountTokensRequest) -> dict[str, int]:
    """Estimate input token count from the flattened prompt length."""
    max_tool_chars, max_prompt_chars = _get_prompt_limits(request)
    built = build_prompt(
        body,
        max_tool_result_chars=max_tool_chars,
        max_prompt_chars=max_prompt_chars,
    )
    est = max(1, len(built.prompt_text) // 4)
    return {"input_tokens": est}


@router.post("/messages", dependencies=[Depends(require_agent_key)])
async def create_message(request: Request, body: MessagesRequest) -> Any:
    """Submit a MessagesRequest to the webchat job queue and return JSON or SSE."""
    job_manager = getattr(request.app.state, "job_manager", None)
    if job_manager is None:
        return anthropic_error(503, "overloaded_error", "Job manager is not initialized.")

    ip_hash = _client_ip_hash(request)

    try:
        result = await job_manager.submit_and_wait(
            body,
            ip_hash,
            is_disconnected=request.is_disconnected,
        )
    except HTTPException:
        raise
    except Exception as exc:
        return _map_execution_error(exc)

    msg_id = f"msg_{uuid4().hex[:24]}"
    tokens_est = getattr(result, "tokens_est", None) or {}
    input_tokens = int(tokens_est.get("input", 0))
    output_tokens = int(tokens_est.get("output", 0))
    content_blocks = list(getattr(result, "content_blocks", []))
    stop_reason = str(getattr(result, "stop_reason", "end_turn"))

    if body.stream:
        return StreamingResponse(
            _stream_anthropic_message(
                msg_id=msg_id,
                model=body.model,
                content_blocks=content_blocks,
                stop_reason=stop_reason,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    return JSONResponse(
        status_code=200,
        content={
            "id": msg_id,
            "type": "message",
            "role": "assistant",
            "model": body.model,
            "content": content_blocks,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
            },
        },
    )
