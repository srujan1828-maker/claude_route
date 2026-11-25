"""Parser and validator for the @@TOOL_CALL@@{json}@@END@@ webchat tool protocol."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Literal
from uuid import uuid4

import jsonschema

from app.models import ToolDef

_TOOL_START = "@@TOOL_CALL@@"
_TOOL_END = "@@END@@"
_TOOL_BLOCK_RE = re.compile(r"@@TOOL_CALL@@(.*?)@@END@@", re.DOTALL)
_BACKTICK_FENCE_OPEN_RE = re.compile(r"^[ \t]{0,3}(`{3,})[^`]*$")
_TILDE_FENCE_OPEN_RE = re.compile(r"^[ \t]{0,3}(~{3,}).*$")
_INLINE_TRIPLE_BACKTICK_RE = re.compile(r"```[^\n`]*?```")


@dataclass
class ParsedReply:
    """Structured result of parsing a raw webchat reply."""

    content_blocks: list[dict[str, Any]]
    tool_calls: list[dict[str, Any]]
    stop_reason: Literal["end_turn", "tool_use"]
    validation_errors: list[str]


def _find_fenced_spans(text: str) -> list[tuple[int, int]]:
    """Return character offset spans [start, end) enclosed in CommonMark fenced code blocks."""
    spans: list[tuple[int, int]] = []
    offset = 0
    in_fence = False
    fence_char = ""
    fence_len = 0
    fence_start = 0

    for line in text.splitlines(keepends=True):
        stripped_line = line.rstrip("\r\n")
        if not in_fence:
            m = _BACKTICK_FENCE_OPEN_RE.match(stripped_line) or _TILDE_FENCE_OPEN_RE.match(
                stripped_line
            )
            if m:
                in_fence = True
                fence_char = m.group(1)[0]
                fence_len = len(m.group(1))
                fence_start = offset
        else:
            close_m = re.match(
                rf"^[ \t]{{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*$",
                stripped_line,
            )
            if close_m:
                spans.append((fence_start, offset + len(line)))
                in_fence = False
                fence_char = ""
                fence_len = 0
        offset += len(line)

    if in_fence:
        spans.append((fence_start, len(text)))

    # Also detect inline single-line ```...``` snippets outside multiline fences.
    for m in _INLINE_TRIPLE_BACKTICK_RE.finditer(text):
        s, e = m.span()
        if not any(fs <= s and e <= fe for fs, fe in spans):
            spans.append((s, e))

    spans.sort()
    return spans


def _is_inside_spans(pos: int, spans: list[tuple[int, int]]) -> bool:
    """Check whether character index pos lies inside any fenced span."""
    return any(start <= pos < end for start, end in spans)


def _validate_tool_payload(
    raw_json: str,
    call_index: int,
    tool_map: dict[str, ToolDef],
) -> tuple[dict[str, Any] | None, str | None]:
    """Parse and validate a single tool call JSON payload against declared tools."""
    payload_str = raw_json.strip()
    try:
        parsed = json.loads(payload_str)
    except json.JSONDecodeError as exc:
        return None, f"Tool call #{call_index}: invalid JSON ({exc.msg} at pos {exc.pos})."

    if not isinstance(parsed, dict):
        return None, (
            f"Tool call #{call_index}: expected a JSON object, got {type(parsed).__name__}."
        )

    name = parsed.get("name")
    if not isinstance(name, str) or not name.strip():
        return None, f"Tool call #{call_index}: missing or non-string 'name' field."

    tool_def = tool_map.get(name)
    if tool_def is None:
        available = ", ".join(sorted(tool_map.keys()))
        return None, (
            f"Tool call #{call_index}: unknown tool '{name}'. Available tools: {available}."
        )

    if "input" in parsed:
        tool_input = parsed["input"]
        if not isinstance(tool_input, dict):
            return None, (
                f"Tool call #{call_index} ({name}): 'input' must be a JSON object, "
                f"got {type(tool_input).__name__}."
            )
    else:
        tool_input = {}

    try:
        jsonschema.validate(instance=tool_input, schema=tool_def.input_schema)
    except jsonschema.ValidationError as exc:
        return None, (
            f"Tool call #{call_index} ({name}): input failed JSON Schema validation: "
            f"{exc.message}."
        )
    except jsonschema.SchemaError as exc:
        return None, (
            f"Tool call #{call_index} ({name}): tool has invalid input_schema: {exc.message}."
        )

    tool_use_block: dict[str, Any] = {
        "type": "tool_use",
        "id": f"toolu_{uuid4().hex[:24]}",
        "name": name,
        "input": tool_input,
    }
    return tool_use_block, None


def parse_reply(raw_text: str, tools: list[ToolDef] | None) -> ParsedReply:
    """Parse a webchat reply into Anthropic content blocks and validated tool calls.

    If `tools` is empty or None, all `@@TOOL_CALL@@...@@END@@` markers are treated as
    plain text (defense against prompt/tool-call injection).
    Markers inside markdown triple-backtick code fences are also treated as plain text.
    """
    if not tools:
        return ParsedReply(
            content_blocks=[{"type": "text", "text": raw_text}],
            tool_calls=[],
            stop_reason="end_turn",
            validation_errors=[],
        )

    tool_map: dict[str, ToolDef] = {t.name: t for t in tools}
    fenced_spans = _find_fenced_spans(raw_text)

    matches = [
        m
        for m in _TOOL_BLOCK_RE.finditer(raw_text)
        if not _is_inside_spans(m.start(), fenced_spans)
    ]

    content_blocks: list[dict[str, Any]] = []
    tool_calls: list[dict[str, Any]] = []
    validation_errors: list[str] = []

    cursor = 0
    for idx, match in enumerate(matches, start=1):
        prose = raw_text[cursor : match.start()]
        if prose.strip():
            content_blocks.append({"type": "text", "text": prose.strip()})

        tool_block, err = _validate_tool_payload(match.group(1), idx, tool_map)
        if err is not None:
            validation_errors.append(err)
            content_blocks.append({"type": "text", "text": match.group(0)})
        elif tool_block is not None:
            tool_calls.append(tool_block)
            content_blocks.append(tool_block)

        cursor = match.end()

    trailing = raw_text[cursor:]
    # Check for unclosed @@TOOL_CALL@@ markers outside fences in unmatched segments.
    unmatched_pos = 0
    for m in matches:
        segment = raw_text[unmatched_pos : m.start()]
        for marker_match in re.finditer(re.escape(_TOOL_START), segment):
            abs_pos = unmatched_pos + marker_match.start()
            if not _is_inside_spans(abs_pos, fenced_spans):
                validation_errors.append(
                    f"Unclosed {_TOOL_START} marker missing {_TOOL_END}."
                )
        unmatched_pos = m.end()

    for marker_match in re.finditer(re.escape(_TOOL_START), trailing):
        abs_pos = cursor + marker_match.start()
        if not _is_inside_spans(abs_pos, fenced_spans):
            validation_errors.append(
                f"Unclosed {_TOOL_START} marker missing {_TOOL_END}."
            )

    if trailing.strip():
        content_blocks.append({"type": "text", "text": trailing.strip()})

    if not content_blocks:
        content_blocks.append({"type": "text", "text": raw_text})

    stop_reason: Literal["end_turn", "tool_use"] = (
        "tool_use" if (tool_calls and not validation_errors) else "end_turn"
    )

    return ParsedReply(
        content_blocks=content_blocks,
        tool_calls=tool_calls,
        stop_reason=stop_reason,
        validation_errors=validation_errors,
    )


def build_correction_prompt(errors: list[str], tools: list[ToolDef] | None = None) -> str:
    """Build a concise follow-up correction prompt for a single auto-retry."""
    error_lines = "\n".join(f"- {e}" for e in errors) if errors else "- Invalid tool call format."
    tool_hint = ""
    if tools:
        names = ", ".join(t.name for t in tools)
        tool_hint = f"\nDeclared tool names: {names}\n"

    return (
        "Your previous tool call could not be parsed or failed schema validation:\n"
        f"{error_lines}\n"
        f"{tool_hint}"
        "Please re-output your response correctly.\n"
        f"Every tool call MUST be at top level (not inside markdown code fences) in this exact "
        f"format:\n"
        f'{_TOOL_START}{{"name":"<tool_name>","input":{{...}}}}{_TOOL_END}\n'
        "Ensure valid JSON matching the tool's input_schema, or answer in plain text without "
        "tool markers."
    )
