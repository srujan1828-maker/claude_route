"""Async HTTP provider clients (Grok/OpenAI-compatible, Gemini API, Anthropic API)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import httpx

from app.bridge.prompt_builder import (
    _flatten_message_content,
    _flatten_system,
    _flatten_tool_result_content,
    _format_tools_section,
)
from app.bridge.tool_protocol import parse_reply
from app.models import MessagesRequest
from app.providers.store import ProviderRecord
from app.storage.redaction import redact_secrets


class ProviderQuotaError(RuntimeError):
    """Raised when a provider rejects a request due to exhausted tokens, credits, or rate limits."""

    def __init__(
        self,
        message: str,
        *,
        is_permanent: bool = False,
        retry_after_s: float = 60.0,
    ) -> None:
        super().__init__(message)
        self.is_permanent = is_permanent
        self.retry_after_s = retry_after_s


class ProviderAuthError(RuntimeError):
    """Raised when a provider rejects an API key (401/403)."""


class ProviderConfigError(RuntimeError):
    """Raised when a provider rejects the configured model or endpoint (404/410)."""


class ProviderTransientError(RuntimeError):
    """Raised on temporary HTTP 5xx, network timeout, or malformed upstream response."""


@dataclass
class ProviderCallResult:
    """Normalized execution output from any external API provider."""

    content_blocks: list[dict[str, Any]]
    tool_calls: list[dict[str, Any]]
    stop_reason: str
    reply_text: str
    input_tokens: int
    output_tokens: int


_QUOTA_PATTERNS = re.compile(
    r"(quota|insufficient_quota|credit|balance|billing|rate[_\s-]*limit|"
    r"resource_exhausted|tokens?\s+limit|exceeded|payment\s+required|"
    r"spending\s+limit|out\s+of\s+credits|too\s+many\s+requests)",
    re.IGNORECASE,
)

_PERMANENT_QUOTA_PATTERNS = re.compile(
    r"(insufficient_quota|credit|balance|billing|payment\s+required|"
    r"spending\s+limit|out\s+of\s+credits|exceeded\s+your\s+current\s+quota|"
    r"monthly\s+limit|hard\s+limit)",
    re.IGNORECASE,
)


def _extract_error_message(body_text: str) -> str:
    try:
        parsed = json.loads(body_text)
        if isinstance(parsed, dict):
            err = parsed.get("error")
            if isinstance(err, dict):
                return str(err.get("message") or err.get("status") or body_text[:300])
            if isinstance(err, str):
                return err
            if "message" in parsed:
                return str(parsed["message"])
    except Exception:
        pass
    return body_text.strip()[:300] or "Upstream API error"


def _parse_retry_after(headers: httpx.Headers) -> float:
    raw = headers.get("retry-after")
    if raw:
        try:
            return max(5.0, min(600.0, float(raw)))
        except ValueError:
            pass
    return 60.0


def _raise_for_provider_http_error(
    provider: ProviderRecord,
    resp: httpx.Response,
) -> None:
    pname = redact_secrets(provider.name)
    msg = redact_secrets(_extract_error_message(resp.text))
    status = resp.status_code

    if status == 402:
        raise ProviderQuotaError(
            redact_secrets(f"{pname} billing/credits exhausted (402): {msg}"),
            is_permanent=True,
            retry_after_s=3600.0,
        )

    if status == 429 or _QUOTA_PATTERNS.search(msg):
        is_perm = bool(_PERMANENT_QUOTA_PATTERNS.search(msg))
        retry_s = _parse_retry_after(resp.headers)
        raise ProviderQuotaError(
            redact_secrets(f"{pname} quota/rate limit ({status}): {msg}"),
            is_permanent=is_perm,
            retry_after_s=retry_s,
        )

    if status in (401, 403):
        raise ProviderAuthError(
            redact_secrets(f"{pname} authentication failed ({status}): {msg}")
        )

    if status in (404, 410):
        raise ProviderConfigError(
            redact_secrets(f"{pname} model/endpoint rejected ({status}): {msg}")
        )

    if status >= 500:
        raise ProviderTransientError(
            redact_secrets(f"{pname} upstream error ({status}): {msg}")
        )

    raise ProviderTransientError(
        redact_secrets(f"{pname} request rejected ({status}): {msg}")
    )


def _parse_json_response(provider: ProviderRecord, resp: httpx.Response) -> dict[str, Any]:
    try:
        data = resp.json()
    except (ValueError, json.JSONDecodeError) as exc:
        raise ProviderTransientError(
            redact_secrets(
                f"{provider.name} returned invalid JSON ({resp.status_code}): {resp.text[:200]}"
            )
        ) from exc
    if not isinstance(data, dict):
        raise ProviderTransientError(
            redact_secrets(f"{provider.name} returned unexpected JSON payload type.")
        )
    return data


def _build_system_with_obsidian(
    request: MessagesRequest,
    obsidian_context: str,
) -> str:
    base = _flatten_system(request.system)
    if not obsidian_context.strip():
        return base
    if not base:
        return obsidian_context.strip()
    return f"{base}\n\n{obsidian_context.strip()}"


def _to_openai_messages(
    request: MessagesRequest,
    system_text: str,
    max_tool_result_chars: int,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if system_text:
        out.append({"role": "system", "content": system_text})

    for msg in request.messages:
        role = "user" if msg.role == "user" else (
            "assistant" if msg.role == "assistant" else "system"
        )
        if isinstance(msg.content, str):
            out.append({"role": role, "content": msg.content})
            continue

        if role == "assistant":
            text_parts: list[str] = []
            tool_calls: list[dict[str, Any]] = []
            for block in msg.content:
                if not isinstance(block, dict):
                    text_parts.append(str(block))
                    continue
                btype = block.get("type")
                if btype == "text":
                    t = str(block.get("text", ""))
                    if t:
                        text_parts.append(t)
                elif btype == "tool_use":
                    tool_calls.append(
                        {
                            "id": str(block.get("id") or f"call_{uuid4().hex[:16]}"),
                            "type": "function",
                            "function": {
                                "name": str(block.get("name", "")),
                                "arguments": json.dumps(
                                    block.get("input", {}), ensure_ascii=False
                                ),
                            },
                        }
                    )
                elif "text" in block:
                    text_parts.append(str(block["text"]))
            item: dict[str, Any] = {"role": "assistant"}
            fallback_content = "" if not tool_calls else None
            item["content"] = "\n".join(text_parts) if text_parts else fallback_content
            if tool_calls:
                item["tool_calls"] = tool_calls
            out.append(item)
            continue

        # User / system messages: split tool_result blocks into OpenAI role="tool" messages
        pending_user_texts: list[str] = []
        for block in msg.content:
            if not isinstance(block, dict):
                pending_user_texts.append(str(block))
                continue
            btype = block.get("type")
            if btype == "tool_result":
                if pending_user_texts:
                    out.append({"role": role, "content": "\n".join(pending_user_texts)})
                    pending_user_texts = []
                tid = str(block.get("tool_use_id", ""))
                body = _flatten_tool_result_content(block.get("content"), max_tool_result_chars)
                out.append({"role": "tool", "tool_call_id": tid, "content": body})
            elif btype == "text":
                t = str(block.get("text", ""))
                if t:
                    pending_user_texts.append(t)
            elif btype == "image":
                pending_user_texts.append("[image omitted]")
            elif "text" in block:
                pending_user_texts.append(str(block["text"]))
        if pending_user_texts:
            out.append({"role": role, "content": "\n".join(pending_user_texts)})

    return out


_THINK_PREFIX_RE = re.compile(r"^\s*<think>.*?</think>\s*", re.DOTALL | re.IGNORECASE)
_TOOLS_UNSUPPORTED_RE = re.compile(
    r"(tool|function).*(not\s+support|unsupported|does\s+not\s+support|unrecognized|not\s+allowed)|"
    r"(not\s+support|unsupported).*(tool|function)",
    re.IGNORECASE,
)


def _strip_leading_think(text: str) -> str:
    """Strip leading <think>...</think> reasoning block if non-empty output follows it."""
    stripped = _THINK_PREFIX_RE.sub("", text, count=1).strip()
    return stripped if stripped else text.strip()


def _to_prompt_only_openai_messages(
    request: MessagesRequest,
    system_text: str,
    max_tool_result_chars: int,
) -> list[dict[str, Any]]:
    """Convert request into prompt-only OpenAI messages with @@TOOL_CALL@@ instructions."""
    tools_sec = _format_tools_section(request)
    full_sys = "\n\n".join(part for part in (system_text, tools_sec) if part.strip())
    out: list[dict[str, Any]] = []
    if full_sys:
        out.append({"role": "system", "content": full_sys})
    for msg in request.messages:
        role = "assistant" if msg.role == "assistant" else "user"
        body = _flatten_message_content(msg.content, max_tool_result_chars)
        if body:
            out.append({"role": role, "content": body})
    if not any(m["role"] == "user" for m in out):
        out.append({"role": "user", "content": "Continue."})
    return out


async def _call_openai_compatible(
    provider: ProviderRecord,
    request: MessagesRequest,
    obsidian_context: str,
    *,
    timeout_s: float,
    max_tool_result_chars: int,
    client: httpx.AsyncClient | None = None,
) -> ProviderCallResult:
    base = (provider.base_url or "https://api.x.ai/v1").rstrip("/")
    url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"

    headers: dict[str, str] = {"Content-Type": "application/json"}
    if provider.api_key.strip():
        headers["Authorization"] = f"Bearer {provider.api_key.strip()}"

    sys_text = _build_system_with_obsidian(request, obsidian_context)
    payload: dict[str, Any] = {
        "model": provider.model,
        "messages": _to_openai_messages(request, sys_text, max_tool_result_chars),
        "max_tokens": min(int(request.max_tokens), 8192),
    }
    if request.temperature is not None:
        payload["temperature"] = request.temperature
    if request.tools:
        payload["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": (t.description or t.name)[:1024],
                    "parameters": t.input_schema or {"type": "object", "properties": {}},
                },
            }
            for t in request.tools
        ]

    async def _send(req_payload: dict[str, Any]) -> httpx.Response:
        owns_client = client is None
        http = client or httpx.AsyncClient(timeout=timeout_s)
        try:
            return await http.post(url, headers=headers, json=req_payload)
        except httpx.TimeoutException as exc:
            raise ProviderTransientError(
                redact_secrets(f"{provider.name} timed out after {timeout_s}s.")
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderTransientError(
                redact_secrets(f"{provider.name} connection error: {exc}")
            ) from exc
        finally:
            if owns_client:
                await http.aclose()

    resp = await _send(payload)
    if (
        resp.status_code in (400, 422)
        and request.tools
        and _TOOLS_UNSUPPORTED_RE.search(resp.text)
    ):
        fallback_payload: dict[str, Any] = {
            "model": provider.model,
            "messages": _to_prompt_only_openai_messages(
                request, sys_text, max_tool_result_chars
            ),
            "max_tokens": min(int(request.max_tokens), 8192),
        }
        if request.temperature is not None:
            fallback_payload["temperature"] = request.temperature
        resp = await _send(fallback_payload)

    if resp.status_code >= 400:
        _raise_for_provider_http_error(provider, resp)

    data = _parse_json_response(provider, resp)
    choices = data.get("choices") or []
    if not choices:
        raise ProviderTransientError(redact_secrets(f"{provider.name} returned empty choices."))

    msg_obj = choices[0].get("message") or {}
    raw_content = msg_obj.get("content") or ""
    if isinstance(raw_content, list):
        raw_content = "\n".join(
            str(p.get("text", "")) if isinstance(p, dict) else str(p) for p in raw_content
        )
    text_reply = str(raw_content).strip()
    native_tcs = msg_obj.get("tool_calls") or []
    if not text_reply and not native_tcs and msg_obj.get("reasoning_content"):
        text_reply = str(msg_obj["reasoning_content"]).strip()

    content_blocks: list[dict[str, Any]] = []
    tool_calls: list[dict[str, Any]] = []

    if native_tcs:
        if text_reply:
            content_blocks.append({"type": "text", "text": text_reply})
        for tc in native_tcs:
            fn = tc.get("function") or {}
            name = str(fn.get("name", ""))
            args_raw = fn.get("arguments", "{}")
            try:
                args = json.loads(args_raw) if isinstance(args_raw, str) else dict(args_raw)
                if not isinstance(args, dict):
                    args = {}
            except json.JSONDecodeError:
                args = {}
            tb = {
                "type": "tool_use",
                "id": str(tc.get("id") or f"toolu_{uuid4().hex[:24]}"),
                "name": name,
                "input": args,
            }
            tool_calls.append(tb)
            content_blocks.append(tb)
        stop_reason = "tool_use"
        reply_summary = text_reply or f"[{len(tool_calls)} tool call(s)]"
    else:
        cleaned_reply = _strip_leading_think(text_reply)
        parsed = parse_reply(cleaned_reply, request.tools)
        content_blocks = parsed.content_blocks
        tool_calls = parsed.tool_calls
        stop_reason = parsed.stop_reason
        reply_summary = cleaned_reply

    usage = data.get("usage") or {}
    in_tok = int(usage.get("prompt_tokens") or 0)
    out_tok = int(usage.get("completion_tokens") or max(1, len(reply_summary) // 4))
    return ProviderCallResult(
        content_blocks=content_blocks,
        tool_calls=tool_calls,
        stop_reason=stop_reason,
        reply_text=reply_summary,
        input_tokens=in_tok,
        output_tokens=out_tok,
    )


_GEMINI_UNSUPPORTED_SCHEMA_KEYS = frozenset(
    {
        "$schema",
        "$id",
        "additionalProperties",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "const",
        "default",
        "propertyNames",
        "examples",
    }
)


def _sanitize_gemini_schema(schema: Any) -> dict[str, Any]:
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}
    cleaned: dict[str, Any] = {}
    for key, val in schema.items():
        if key in _GEMINI_UNSUPPORTED_SCHEMA_KEYS:
            continue
        if key == "type" and isinstance(val, list):
            non_null = [t for t in val if t != "null"]
            cleaned[key] = non_null[0] if non_null else "string"
        elif key == "properties" and isinstance(val, dict):
            cleaned[key] = {k: _sanitize_gemini_schema(v) for k, v in val.items()}
        elif key == "items" and isinstance(val, dict):
            cleaned[key] = _sanitize_gemini_schema(val)
        elif key in ("anyOf", "oneOf", "allOf") and isinstance(val, list) and val:
            first = _sanitize_gemini_schema(val[0])
            cleaned.update(first)
        else:
            cleaned[key] = val
    if "type" not in cleaned:
        cleaned["type"] = "object"
    return cleaned


async def _call_gemini_api(
    provider: ProviderRecord,
    request: MessagesRequest,
    obsidian_context: str,
    *,
    timeout_s: float,
    max_tool_result_chars: int,
    client: httpx.AsyncClient | None = None,
) -> ProviderCallResult:
    base = (provider.base_url or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
    url = f"{base}/models/{provider.model}:generateContent"
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": provider.api_key.strip(),
    }

    tool_names_by_id: dict[str, str] = {}
    contents: list[dict[str, Any]] = []
    for msg in request.messages:
        gem_role = "model" if msg.role == "assistant" else "user"
        if isinstance(msg.content, str):
            contents.append({"role": gem_role, "parts": [{"text": msg.content}]})
            continue

        parts: list[dict[str, Any]] = []
        for block in msg.content:
            if not isinstance(block, dict):
                parts.append({"text": str(block)})
                continue
            btype = block.get("type")
            if btype == "text":
                t = str(block.get("text", ""))
                if t:
                    parts.append({"text": t})
            elif btype == "tool_use":
                tid = str(block.get("id", ""))
                name = str(block.get("name", ""))
                if tid and name:
                    tool_names_by_id[tid] = name
                parts.append(
                    {
                        "functionCall": {
                            "name": name,
                            "args": block.get("input", {}),
                        }
                    }
                )
            elif btype == "tool_result":
                tid = str(block.get("tool_use_id", ""))
                fn_name = tool_names_by_id.get(tid, "tool")
                body = _flatten_tool_result_content(block.get("content"), max_tool_result_chars)
                parts.append(
                    {
                        "functionResponse": {
                            "name": fn_name,
                            "response": {"result": body},
                        }
                    }
                )
            elif "text" in block:
                parts.append({"text": str(block["text"])})
        if parts:
            contents.append({"role": gem_role, "parts": parts})

    payload: dict[str, Any] = {
        "contents": contents,
        "generationConfig": {"maxOutputTokens": min(int(request.max_tokens), 8192)},
    }
    if request.temperature is not None:
        payload["generationConfig"]["temperature"] = request.temperature

    sys_text = _build_system_with_obsidian(request, obsidian_context)
    if sys_text:
        payload["systemInstruction"] = {"parts": [{"text": sys_text}]}

    if request.tools:
        payload["tools"] = [
            {
                "functionDeclarations": [
                    {
                        "name": t.name,
                        "description": (t.description or t.name)[:1024],
                        "parameters": _sanitize_gemini_schema(t.input_schema),
                    }
                    for t in request.tools
                ]
            }
        ]

    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=timeout_s)
    try:
        resp = await http.post(url, headers=headers, json=payload)
    except httpx.TimeoutException as exc:
        raise ProviderTransientError(
            redact_secrets(f"{provider.name} timed out after {timeout_s}s.")
        ) from exc
    except httpx.HTTPError as exc:
        raise ProviderTransientError(
            redact_secrets(f"{provider.name} connection error: {exc}")
        ) from exc
    finally:
        if owns_client:
            await http.aclose()

    if resp.status_code >= 400:
        _raise_for_provider_http_error(provider, resp)

    data = _parse_json_response(provider, resp)
    candidates = data.get("candidates") or []
    if not candidates:
        raise ProviderTransientError(redact_secrets(f"{provider.name} returned no candidates."))

    cand_parts = (candidates[0].get("content") or {}).get("parts") or []
    content_blocks: list[dict[str, Any]] = []
    tool_calls: list[dict[str, Any]] = []
    text_pieces: list[str] = []

    for part in cand_parts:
        if not isinstance(part, dict):
            continue
        if part.get("thought"):
            continue
        if "text" in part and part["text"]:
            txt = str(part["text"])
            text_pieces.append(txt)
            content_blocks.append({"type": "text", "text": txt})
        elif "functionCall" in part and isinstance(part["functionCall"], dict):
            fc = part["functionCall"]
            args = fc.get("args") if isinstance(fc.get("args"), dict) else {}
            tb = {
                "type": "tool_use",
                "id": f"toolu_{uuid4().hex[:24]}",
                "name": str(fc.get("name", "")),
                "input": args,
            }
            tool_calls.append(tb)
            content_blocks.append(tb)

    if not content_blocks:
        content_blocks = [{"type": "text", "text": ""}]

    stop_reason = "tool_use" if tool_calls else "end_turn"
    reply_summary = "\n".join(text_pieces).strip() or (
        f"[{len(tool_calls)} tool call(s)]" if tool_calls else ""
    )
    usage = data.get("usageMetadata") or {}
    return ProviderCallResult(
        content_blocks=content_blocks,
        tool_calls=tool_calls,
        stop_reason=stop_reason,
        reply_text=reply_summary,
        input_tokens=int(usage.get("promptTokenCount") or 0),
        output_tokens=int(usage.get("candidatesTokenCount") or max(1, len(reply_summary) // 4)),
    )


def _as_anthropic_blocks(content: str | list[dict[str, Any]]) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    return list(content)


def _merge_anthropic_content(
    left: str | list[dict[str, Any]],
    right: str | list[dict[str, Any]],
) -> str | list[dict[str, Any]]:
    if isinstance(left, str) and isinstance(right, str):
        if not left:
            return right
        if not right:
            return left
        return f"{left}\n\n{right}"
    return [*_as_anthropic_blocks(left), *_as_anthropic_blocks(right)]


def _to_anthropic_messages(
    request: MessagesRequest,
    base_system: str,
    max_tool_result_chars: int,
) -> tuple[str, list[dict[str, Any]]]:
    """Fold system/developer roles for Anthropic /v1/messages compatibility."""
    msgs = list(request.messages)
    sys_parts: list[str] = [base_system] if base_system.strip() else []

    has_dialog = any(m.role in {"user", "assistant"} for m in msgs)
    idx = 0
    if has_dialog:
        while idx < len(msgs) and msgs[idx].role in {"system", "developer"}:
            flat = _flatten_message_content(msgs[idx].content, max_tool_result_chars).strip()
            if flat:
                sys_parts.append(flat)
            idx += 1

    converted: list[dict[str, Any]] = []
    for msg in msgs[idx:]:
        if msg.role in {"system", "developer"}:
            flat = _flatten_message_content(msg.content, max_tool_result_chars).strip()
            label = "Developer" if msg.role == "developer" else "System"
            content: str | list[dict[str, Any]] = (
                f"[{label}]\n{flat}" if flat else f"[{label}]"
            )
            role = "user"
        else:
            role = msg.role
            content = msg.model_dump()["content"]

        if converted and converted[-1]["role"] == role:
            converted[-1]["content"] = _merge_anthropic_content(
                converted[-1]["content"], content
            )
        else:
            converted.append({"role": role, "content": content})

    if not converted:
        fallback_text = sys_parts.pop() if sys_parts else "Continue."
        converted.append({"role": "user", "content": fallback_text or "Continue."})
    elif converted[0]["role"] != "user":
        converted.insert(0, {"role": "user", "content": "[Context]"})

    return "\n\n".join(sys_parts).strip(), converted


async def _call_anthropic_api(
    provider: ProviderRecord,
    request: MessagesRequest,
    obsidian_context: str,
    *,
    timeout_s: float,
    max_tool_result_chars: int = 12000,
    client: httpx.AsyncClient | None = None,
) -> ProviderCallResult:
    base = (provider.base_url or "https://api.anthropic.com").rstrip("/")
    url = base if base.endswith("/v1/messages") else (
        f"{base}/messages" if base.endswith("/v1") else f"{base}/v1/messages"
    )
    headers = {
        "x-api-key": provider.api_key.strip(),
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    raw_sys_text = _build_system_with_obsidian(request, obsidian_context)
    sys_text, anthropic_messages = _to_anthropic_messages(
        request, raw_sys_text, max_tool_result_chars
    )
    payload: dict[str, Any] = {
        "model": provider.model,
        "max_tokens": int(request.max_tokens),
        "messages": anthropic_messages,
    }
    if sys_text:
        payload["system"] = sys_text
    if request.tools:
        payload["tools"] = [t.model_dump(exclude_none=True) for t in request.tools]
    if request.temperature is not None:
        payload["temperature"] = request.temperature

    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=timeout_s)
    try:
        resp = await http.post(url, headers=headers, json=payload)
    except httpx.TimeoutException as exc:
        raise ProviderTransientError(
            redact_secrets(f"{provider.name} timed out after {timeout_s}s.")
        ) from exc
    except httpx.HTTPError as exc:
        raise ProviderTransientError(
            redact_secrets(f"{provider.name} connection error: {exc}")
        ) from exc
    finally:
        if owns_client:
            await http.aclose()

    if resp.status_code >= 400:
        _raise_for_provider_http_error(provider, resp)

    data = _parse_json_response(provider, resp)
    raw_blocks = data.get("content") or []
    content_blocks: list[dict[str, Any]] = []
    tool_calls: list[dict[str, Any]] = []
    text_pieces: list[str] = []
    for block in raw_blocks:
        if not isinstance(block, dict):
            continue
        content_blocks.append(block)
        if block.get("type") == "text":
            text_pieces.append(str(block.get("text", "")))
        elif block.get("type") == "tool_use":
            tool_calls.append(block)

    usage = data.get("usage") or {}
    reply_summary = "\n".join(text_pieces).strip() or (
        f"[{len(tool_calls)} tool call(s)]" if tool_calls else ""
    )
    return ProviderCallResult(
        content_blocks=content_blocks or [{"type": "text", "text": ""}],
        tool_calls=tool_calls,
        stop_reason=str(data.get("stop_reason") or ("tool_use" if tool_calls else "end_turn")),
        reply_text=reply_summary,
        input_tokens=int(usage.get("input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0),
    )


async def execute_api_provider(
    provider: ProviderRecord,
    request: MessagesRequest,
    *,
    obsidian_context: str = "",
    timeout_s: float = 120.0,
    max_tool_result_chars: int = 12000,
    client: httpx.AsyncClient | None = None,
) -> ProviderCallResult:
    """Invoke a configured non-browser AI API provider and return normalized results."""
    if provider.kind == "gemini":
        return await _call_gemini_api(
            provider,
            request,
            obsidian_context,
            timeout_s=timeout_s,
            max_tool_result_chars=max_tool_result_chars,
            client=client,
        )
    if provider.kind == "anthropic":
        return await _call_anthropic_api(
            provider,
            request,
            obsidian_context,
            timeout_s=timeout_s,
            max_tool_result_chars=max_tool_result_chars,
            client=client,
        )
    return await _call_openai_compatible(
        provider,
        request,
        obsidian_context,
        timeout_s=timeout_s,
        max_tool_result_chars=max_tool_result_chars,
        client=client,
    )


async def test_provider_connection(provider: ProviderRecord) -> dict[str, Any]:
    """Run a quick sanity request against a configured API provider."""
    from app.models import MessageInput

    probe = MessagesRequest(
        model=provider.model or "web-bridge",
        max_tokens=512,
        messages=[MessageInput(role="user", content="Reply with OK.")],
    )
    res = await execute_api_provider(provider, probe, timeout_s=30.0)
    return {
        "ok": True,
        "provider_id": provider.id,
        "model": provider.model,
        "reply": res.reply_text[:120],
        "input_tokens": res.input_tokens,
        "output_tokens": res.output_tokens,
    }
