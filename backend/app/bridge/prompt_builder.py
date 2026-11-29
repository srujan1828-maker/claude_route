"""Prompt flattening and truncation utilities for WebChat Bridge."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from app.models import CountTokensRequest, MessagesRequest


@dataclass
class BuiltPrompt:
    """Flattened prompt representation plus metadata for logging and token estimation."""

    prompt_text: str
    system_chars: int
    n_messages: int
    n_tools: int
    last_user_text: str


def _truncate_text(text: str, max_chars: int) -> str:
    """Truncate text exceeding max_chars keeping 60% head and 40% tail."""
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    head_len = int(max_chars * 0.6)
    tail_len = max_chars - head_len
    omitted = len(text) - head_len - tail_len
    head = text[:head_len]
    tail = text[-tail_len:] if tail_len > 0 else ""
    return f"{head}\n...[truncated {omitted} chars]...\n{tail}"


def _flatten_system(system: str | list[dict[str, Any]] | None) -> str:
    """Flatten string or content-block list system prompt into plain text."""
    if not system:
        return ""
    if isinstance(system, str):
        return system.strip()
    parts: list[str] = []
    for block in system:
        if not isinstance(block, dict):
            parts.append(str(block))
            continue
        btype = block.get("type", "text")
        if btype == "text":
            text = block.get("text", "")
            if text:
                parts.append(str(text))
        elif btype == "image":
            parts.append("[image omitted]")
        elif "text" in block:
            parts.append(str(block["text"]))
        else:
            parts.append(json.dumps(block, ensure_ascii=False))
    return "\n\n".join(parts).strip()


def _flatten_tool_result_content(content: Any, max_tool_result_chars: int) -> str:
    """Flatten tool_result content (str or list of blocks) and apply truncation."""
    if content is None:
        raw = ""
    elif isinstance(content, str):
        raw = content
    elif isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                itype = item.get("type")
                if itype == "text":
                    parts.append(str(item.get("text", "")))
                elif itype == "image":
                    parts.append("[image omitted]")
                elif "text" in item:
                    parts.append(str(item["text"]))
                else:
                    parts.append(json.dumps(item, ensure_ascii=False))
            else:
                parts.append(str(item))
        raw = "\n".join(parts)
    else:
        raw = json.dumps(content, ensure_ascii=False)
    return _truncate_text(raw, max_tool_result_chars)


def _flatten_message_content(
    content: str | list[dict[str, Any]],
    max_tool_result_chars: int,
) -> str:
    """Flatten a message's content (string or Anthropic content blocks)."""
    if isinstance(content, str):
        return content

    parts: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            parts.append(str(block))
            continue
        btype = block.get("type")
        if btype == "text":
            parts.append(str(block.get("text", "")))
        elif btype == "image":
            parts.append("[image omitted]")
        elif btype == "tool_use":
            tool_id = block.get("id", "")
            name = block.get("name", "")
            tool_input = json.dumps(block.get("input", {}), ensure_ascii=False)
            parts.append(f"[Tool Use id={tool_id} name={name}]\n{tool_input}")
        elif btype == "tool_result":
            tool_use_id = block.get("tool_use_id", "")
            is_error = bool(block.get("is_error", False))
            body = _flatten_tool_result_content(block.get("content"), max_tool_result_chars)
            err_tag = " error=true" if is_error else ""
            parts.append(f"[Tool Result tool_use_id={tool_use_id}{err_tag}]\n{body}")
        elif "text" in block:
            parts.append(str(block["text"]))
        else:
            parts.append(json.dumps(block, ensure_ascii=False))
    return "\n".join(p for p in parts if p != "")


def _extract_last_user_text(
    request: MessagesRequest | CountTokensRequest,
    max_tool_result_chars: int,
) -> str:
    """Extract a clean text summary of the most recent user message."""
    for msg in reversed(request.messages):
        if msg.role != "user":
            continue
        if isinstance(msg.content, str):
            return msg.content.strip()
        text_parts: list[str] = []
        fallback_parts: list[str] = []
        for block in msg.content:
            if not isinstance(block, dict):
                text_parts.append(str(block))
                continue
            btype = block.get("type")
            if btype == "text":
                t = str(block.get("text", "")).strip()
                if t:
                    text_parts.append(t)
            elif btype == "image":
                fallback_parts.append("[image omitted]")
            elif btype == "tool_result":
                tid = block.get("tool_use_id", "")
                res_body = _flatten_tool_result_content(
                    block.get("content"), min(max_tool_result_chars, 500)
                )
                fallback_parts.append(f"[tool_result {tid}: {res_body}]")
            elif "text" in block:
                t = str(block["text"]).strip()
                if t:
                    text_parts.append(t)
        if text_parts:
            return "\n".join(text_parts).strip()
        return "\n".join(fallback_parts).strip()
    return ""


def _compact_tool_description(desc: str, max_len: int = 280) -> str:
    clean = " ".join(desc.split())
    if len(clean) <= max_len:
        return clean
    cut = clean[:max_len].rsplit(" ", 1)[0]
    return f"{cut}..."


def _format_tools_section(request: MessagesRequest | CountTokensRequest) -> str:
    """Render tool definitions and strict @@TOOL_CALL@@ protocol instructions."""
    tools = request.tools or []
    if not tools:
        return ""

    tool_specs = [
        {
            "name": t.name,
            "description": _compact_tool_description(t.description or ""),
            "input_schema": t.input_schema or {"type": "object", "properties": {}},
        }
        for t in tools
    ]
    tools_json = json.dumps(tool_specs, separators=(",", ":"), ensure_ascii=False)

    tool_choice_hint = ""
    tool_choice = getattr(request, "tool_choice", None)
    if isinstance(tool_choice, str):
        tool_choice_hint = f"\nTool choice constraint: {tool_choice}."
    elif isinstance(tool_choice, dict) and tool_choice:
        choice_json = json.dumps(tool_choice, ensure_ascii=False)
        tool_choice_hint = f"\nTool choice constraint: {choice_json}."

    return (
        "## Available Tools & Tool Call Protocol\n"
        "You have access to the following tools (JSON Schemas):\n"
        f"{tools_json}\n\n"
        "STRICT TOOL CALL FORMAT:\n"
        "When you want to invoke a tool, output one or more blocks using this exact syntax "
        "at the top level (do NOT wrap tool call markers inside markdown triple-backtick "
        "code fences):\n"
        '@@TOOL_CALL@@{"name":"<tool_name>","input":{...}}@@END@@\n'
        "Rules:\n"
        "- Multiple tool calls in a single response are allowed; emit one "
        "@@TOOL_CALL@@...@@END@@ block per call.\n"
        "- Each payload must be valid single-object JSON with \"name\" (one of the declared "
        "tools above) and \"input\" matching that tool's input_schema.\n"
        "- Do not fabricate tool results; wait for the user's tool_result message.\n"
        "- If no tool is needed, reply normally without @@TOOL_CALL@@ markers."
        f"{tool_choice_hint}"
    )


def build_prompt(
    request: MessagesRequest | CountTokensRequest,
    max_tool_result_chars: int = 12000,
) -> BuiltPrompt:
    """Flatten system, tools, and conversation messages into a single webchat prompt."""
    sections: list[str] = []

    system_text = _flatten_system(request.system)
    if system_text:
        sections.append(f"## Context & Role\n{system_text}")

    tools_section = _format_tools_section(request)
    if tools_section:
        sections.append(tools_section)

    convo_lines: list[str] = []
    for msg in request.messages:
        role_label = "USER" if msg.role == "user" else (
            "ASSISTANT" if msg.role == "assistant" else msg.role.upper()
        )
        body = _flatten_message_content(msg.content, max_tool_result_chars)
        convo_lines.append(f"### {role_label}\n{body}")

    if convo_lines:
        sections.append("## Conversation\n" + "\n\n".join(convo_lines))

    sections.append(
        "## Your Turn\n"
        "Respond as ASSISTANT to the latest USER message above. "
        "Follow all system and tool-call format instructions."
    )

    prompt_text = "\n\n".join(sections)
    last_user_text = _extract_last_user_text(request, max_tool_result_chars)
    n_tools = len(request.tools) if request.tools else 0

    return BuiltPrompt(
        prompt_text=prompt_text,
        system_chars=len(system_text),
        n_messages=len(request.messages),
        n_tools=n_tools,
        last_user_text=last_user_text,
    )
