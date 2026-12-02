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


def _compact_tool_use_input(
    tool_input: Any,
    max_field_chars: int,
) -> dict[str, Any]:
    """Summarize bulky tool_use inputs (e.g. old Write file bodies) while keeping metadata."""
    if not isinstance(tool_input, dict):
        return {}
    compacted: dict[str, Any] = {}
    for key, val in tool_input.items():
        if isinstance(val, str) and len(val) > max_field_chars:
            compacted[key] = f"<omitted {len(val)} chars>"
        else:
            compacted[key] = val
    return compacted


def _flatten_message_content(
    content: str | list[dict[str, Any]],
    max_tool_result_chars: int,
    *,
    compact_tool_use_chars: int | None = None,
    max_text_chars: int = 0,
) -> str:
    """Flatten a message's content (string or Anthropic content blocks)."""
    if isinstance(content, str):
        return _truncate_text(content, max_text_chars) if max_text_chars > 0 else content

    parts: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            parts.append(str(block))
            continue
        btype = block.get("type")
        if btype == "text":
            txt = str(block.get("text", ""))
            if max_text_chars > 0:
                txt = _truncate_text(txt, max_text_chars)
            parts.append(txt)
        elif btype == "image":
            parts.append("[image omitted]")
        elif btype == "tool_use":
            tool_id = block.get("id", "")
            name = block.get("name", "")
            raw_input = block.get("input", {})
            if compact_tool_use_chars is not None:
                raw_input = _compact_tool_use_input(raw_input, compact_tool_use_chars)
            tool_input = json.dumps(raw_input, ensure_ascii=False)
            parts.append(f"[Tool Use id={tool_id} name={name}]\n{tool_input}")
        elif btype == "tool_result":
            tool_use_id = block.get("tool_use_id", "")
            is_error = bool(block.get("is_error", False))
            body = _flatten_tool_result_content(block.get("content"), max_tool_result_chars)
            err_tag = " error=true" if is_error else ""
            parts.append(f"[Tool Result tool_use_id={tool_use_id}{err_tag}]\n{body}")
        elif "text" in block:
            txt = str(block["text"])
            if max_text_chars > 0:
                txt = _truncate_text(txt, max_text_chars)
            parts.append(txt)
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
        "## Autonomous Agent Execution & Tool Call Protocol\n"
        "AGENT MODE: You are an active autonomous coding agent wired to live workspace tools, "
        "NOT a passive chatbot.\n"
        "- ALWAYS perform workspace actions directly by emitting @@TOOL_CALL@@ blocks.\n"
        "- NEVER output shell commands, file code blocks, or copy-paste setup instructions "
        "in prose when a declared tool (Write, Edit, Bash, Read, Glob) can execute them.\n"
        "- Create new files with Write. NEVER call Edit on a file unless you already read "
        "or created that exact file in an earlier successful tool_result.\n"
        "- If a tool call failed or was blocked, do NOT assume that file exists on disk.\n\n"
        "You have access to the following tools (JSON Schemas):\n"
        f"{tools_json}\n\n"
        "STRICT TOOL CALL FORMAT:\n"
        "When invoking tools, output one or more blocks at the top level using:\n"
        '@@TOOL_CALL@@{"name":"<tool_name>","input":{...}}@@END@@\n'
        "For multi-line, HTML/CSS/JS/Python code, or complex strings (e.g. Write content, "
        "Edit old_string/new_string, Bash command), pass metadata fields in JSON and put "
        "the multi-line value inside a markdown code fence after @@FIELD <param_name>@@ "
        "before @@END@@ (use 4+ backticks if the content itself contains triple backticks):\n"
        '@@TOOL_CALL@@{"name":"Write","input":{"file_path":"app.py"}}\n'
        "@@FIELD content@@\n"
        "```python\n"
        'print("hello")\n'
        "```\n"
        "@@END@@\n"
        "Rules:\n"
        "- Multiple tool calls in a single response are allowed; batch independent "
        "Read/Write/Edit calls together in a single response whenever possible.\n"
        "- Do NOT wrap @@TOOL_CALL@@ or @@END@@ markers inside markdown code fences.\n"
        "- Each payload must be valid single-object JSON with \"name\" (one of the declared "
        "tools above) and \"input\" matching that tool's input_schema.\n"
        "- Execute needed tools directly with minimal filler text.\n"
        "- Do not fabricate tool results; wait for the user's tool_result message.\n"
        "- If no tool is needed, reply normally without @@TOOL_CALL@@ markers."
        f"{tool_choice_hint}"
    )


_TURN_FOOTER = (
    "## Your Turn\n"
    "Respond as ASSISTANT to the latest USER message above. "
    "Follow all system and tool-call format instructions."
)

_TURN_FOOTER_AGENT = (
    "## Your Turn\n"
    "Respond as ASSISTANT to the latest USER message above. "
    "If workspace changes or checks are needed, emit @@TOOL_CALL@@...@@END@@ blocks "
    "directly now (never print manual commands/code snippets for the user to run)."
)


def _assemble_prompt(
    system_text: str,
    tools_section: str,
    convo_lines: list[str],
    extra_context: str = "",
) -> str:
    sections: list[str] = []
    if system_text:
        sections.append(f"## Context & Role\n{system_text}")
    if extra_context:
        sections.append(extra_context.strip())
    if tools_section:
        sections.append(tools_section)
    if convo_lines:
        sections.append("## Conversation\n" + "\n\n".join(convo_lines))
    sections.append(_TURN_FOOTER_AGENT if tools_section else _TURN_FOOTER)
    return "\n\n".join(sections)


def _render_convo_lines(
    messages: list[Any],
    *,
    max_tool_result_chars: int,
    keep_recent_full: int | None = None,
    old_tool_result_chars: int = 600,
    old_tool_use_chars: int = 240,
    old_text_chars: int = 1200,
    keep_middle_window: int | None = None,
) -> list[str]:
    total = len(messages)
    cutoff = total if keep_recent_full is None else max(0, total - keep_recent_full)

    if keep_middle_window is not None and total > keep_middle_window + 2:
        tail_start = total - keep_middle_window
        selected_indices = [0, *range(tail_start, total)]
        omitted_count = tail_start - 1
    else:
        selected_indices = list(range(total))
        omitted_count = 0

    lines: list[str] = []
    for pos, idx in enumerate(selected_indices):
        if omitted_count > 0 and pos == 1:
            lines.append(
                f"### SYSTEM\n[... {omitted_count} earlier turns compacted to fit budget ...]"
            )
        msg = messages[idx]
        role_label = (
            "USER"
            if msg.role == "user"
            else ("ASSISTANT" if msg.role == "assistant" else msg.role.upper())
        )
        is_old = keep_recent_full is not None and idx < cutoff
        body = _flatten_message_content(
            msg.content,
            old_tool_result_chars if is_old else max_tool_result_chars,
            compact_tool_use_chars=old_tool_use_chars if is_old else None,
            max_text_chars=old_text_chars if is_old else 0,
        )
        lines.append(f"### {role_label}\n{body}")
    return lines


def build_prompt(
    request: MessagesRequest | CountTokensRequest,
    max_tool_result_chars: int = 12000,
    max_prompt_chars: int = 48000,
    extra_context: str = "",
) -> BuiltPrompt:
    """Flatten system, tools, and conversation messages into a bounded webchat prompt."""
    raw_system_text = _flatten_system(request.system)
    system_text = raw_system_text
    tools_section = _format_tools_section(request)
    brain_context = extra_context.strip()

    convo_lines = _render_convo_lines(
        request.messages,
        max_tool_result_chars=max_tool_result_chars,
    )
    prompt_text = _assemble_prompt(system_text, tools_section, convo_lines, brain_context)

    if max_prompt_chars > 0 and len(prompt_text) > max_prompt_chars:
        # Pass 1: Compact tool payloads/results/prose older than the last 4 turns.
        convo_lines = _render_convo_lines(
            request.messages,
            max_tool_result_chars=max_tool_result_chars,
            keep_recent_full=4,
            old_tool_result_chars=min(max_tool_result_chars, 600),
            old_tool_use_chars=240,
            old_text_chars=1200,
        )
        prompt_text = _assemble_prompt(system_text, tools_section, convo_lines, brain_context)

    if max_prompt_chars > 0 and len(prompt_text) > max_prompt_chars:
        # Pass 2: Collapse middle turns, preserving first user task + last 4 turns.
        convo_lines = _render_convo_lines(
            request.messages,
            max_tool_result_chars=min(max_tool_result_chars, 4000),
            keep_recent_full=2,
            old_tool_result_chars=min(max_tool_result_chars, 300),
            old_tool_use_chars=160,
            old_text_chars=800,
            keep_middle_window=4,
        )
        prompt_text = _assemble_prompt(system_text, tools_section, convo_lines, brain_context)

    if max_prompt_chars > 0 and len(prompt_text) > max_prompt_chars and len(request.messages) > 3:
        # Pass 2b: Keep only first turn + last 2 turns if still over budget.
        convo_lines = _render_convo_lines(
            request.messages,
            max_tool_result_chars=min(max_tool_result_chars, 3000),
            keep_recent_full=2,
            old_tool_result_chars=min(max_tool_result_chars, 300),
            old_tool_use_chars=160,
            old_text_chars=600,
            keep_middle_window=2,
        )
        prompt_text = _assemble_prompt(system_text, tools_section, convo_lines, brain_context)

    if max_prompt_chars > 0 and len(prompt_text) > max_prompt_chars and system_text:
        # Pass 3: Compact oversized system instructions while keeping head & tail rules.
        convo_section = "## Conversation\n" + "\n\n".join(convo_lines) if convo_lines else ""
        overhead = (
            len(tools_section) + len(convo_section) + len(brain_context) + len(_TURN_FOOTER) + 64
        )
        sys_budget = max(2000, max_prompt_chars - overhead)
        if len(system_text) > sys_budget:
            system_text = _truncate_text(system_text, sys_budget)
            prompt_text = _assemble_prompt(system_text, tools_section, convo_lines, brain_context)

    last_user_text = _extract_last_user_text(request, max_tool_result_chars)
    n_tools = len(request.tools) if request.tools else 0

    return BuiltPrompt(
        prompt_text=prompt_text,
        system_chars=len(raw_system_text),
        n_messages=len(request.messages),
        n_tools=n_tools,
        last_user_text=last_user_text,
    )
