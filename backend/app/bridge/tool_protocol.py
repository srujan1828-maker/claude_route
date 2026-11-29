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
_FIELD_MARKER_RE = re.compile(r"@@FIELD[ \t]+([A-Za-z0-9_.-]+)[ \t]*@@")
_FENCE_UNWRAP_OPEN_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})[^\r\n]*\r?\n(.*)$", re.DOTALL)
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


def _unwrap_field_value(raw_value: str) -> str:
    """Extract raw field value, unwrapping a surrounding markdown fence if present."""
    stripped = raw_value.strip()
    m = _FENCE_UNWRAP_OPEN_RE.match(stripped)
    if not m:
        return stripped
    fence_seq = m.group(1)
    fence_char = fence_seq[0]
    fence_len = len(fence_seq)
    rest = m.group(2)
    lines = rest.splitlines(keepends=True)
    if not lines:
        return stripped
    last_line_stripped = lines[-1].rstrip("\r\n")
    close_pat = rf"^[ \t]{{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*$"
    if re.match(close_pat, last_line_stripped):
        inner = "".join(lines[:-1])
        if inner.endswith("\r\n"):
            inner = inner[:-2]
        elif inner.endswith("\n"):
            inner = inner[:-1]
        return inner
    return stripped


def _split_body_fields(
    raw_body: str,
    body_offset: int,
    fenced_spans: list[tuple[int, int]],
) -> tuple[str, dict[str, str]]:
    """Split a tool block body into JSON header and optional @@FIELD name@@ sections."""
    field_matches = [
        m
        for m in _FIELD_MARKER_RE.finditer(raw_body)
        if not _is_inside_spans(body_offset + m.start(), fenced_spans)
    ]
    if not field_matches:
        return raw_body, {}

    json_part = raw_body[: field_matches[0].start()]
    fields: dict[str, str] = {}
    for idx, m in enumerate(field_matches):
        key = m.group(1)
        val_start = m.end()
        val_end = field_matches[idx + 1].start() if idx + 1 < len(field_matches) else len(raw_body)
        fields[key] = _unwrap_field_value(raw_body[val_start:val_end])
    return json_part, fields


def _scan_tool_blocks(
    raw_text: str,
    fenced_spans: list[tuple[int, int]],
) -> tuple[list[tuple[int, int, str]], int]:
    """Find top-level @@TOOL_CALL@@...@@END@@ blocks outside fenced spans.

    Returns (blocks, unclosed_count), where each block is (start, end, inner_body).
    """
    starts = [
        m.start()
        for m in re.finditer(re.escape(_TOOL_START), raw_text)
        if not _is_inside_spans(m.start(), fenced_spans)
    ]
    ends = [
        m.start()
        for m in re.finditer(re.escape(_TOOL_END), raw_text)
        if not _is_inside_spans(m.start(), fenced_spans)
    ]

    blocks: list[tuple[int, int, str]] = []
    unclosed = 0
    end_idx = 0
    min_pos = 0

    for i, s_pos in enumerate(starts):
        if s_pos < min_pos:
            continue
        next_start = starts[i + 1] if i + 1 < len(starts) else len(raw_text)
        while end_idx < len(ends) and ends[end_idx] < s_pos + len(_TOOL_START):
            end_idx += 1
        if end_idx < len(ends) and ends[end_idx] < next_start:
            e_pos = ends[end_idx]
            end_idx += 1
            body = raw_text[s_pos + len(_TOOL_START) : e_pos]
            blocks.append((s_pos, e_pos + len(_TOOL_END), body))
            min_pos = e_pos + len(_TOOL_END)
        else:
            unclosed += 1
            min_pos = s_pos + len(_TOOL_START)

    return blocks, unclosed


def _validate_tool_payload(
    raw_body: str,
    call_index: int,
    tool_map: dict[str, ToolDef],
    *,
    body_offset: int = 0,
    fenced_spans: list[tuple[int, int]] | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Parse and validate a single tool call payload (JSON + optional @@FIELD@@ sections)."""
    json_raw, extra_fields = _split_body_fields(
        raw_body, body_offset, fenced_spans or []
    )
    payload_str = json_raw.strip()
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

    if extra_fields:
        tool_input = {**tool_input, **extra_fields}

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
    Markers inside markdown fenced code blocks at the top level are also treated as plain text.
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
    blocks, unclosed_count = _scan_tool_blocks(raw_text, fenced_spans)

    content_blocks: list[dict[str, Any]] = []
    tool_calls: list[dict[str, Any]] = []
    validation_errors: list[str] = []

    cursor = 0
    for idx, (block_start, block_end, inner_body) in enumerate(blocks, start=1):
        prose = raw_text[cursor:block_start]
        if prose.strip():
            content_blocks.append({"type": "text", "text": prose.strip()})

        tool_block, err = _validate_tool_payload(
            inner_body,
            idx,
            tool_map,
            body_offset=block_start + len(_TOOL_START),
            fenced_spans=fenced_spans,
        )
        if err is not None:
            validation_errors.append(err)
            content_blocks.append({"type": "text", "text": raw_text[block_start:block_end]})
        elif tool_block is not None:
            tool_calls.append(tool_block)
            content_blocks.append(tool_block)

        cursor = block_end

    for _ in range(unclosed_count):
        validation_errors.append(f"Unclosed {_TOOL_START} marker missing {_TOOL_END}.")

    trailing = raw_text[cursor:]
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
        f"Every tool call MUST start with {_TOOL_START} and end with {_TOOL_END} at top level:\n"
        f'{_TOOL_START}{{"name":"<tool_name>","input":{{...}}}}{_TOOL_END}\n'
        "IMPORTANT for multi-line or code parameters (Write content, Edit strings, "
        "Bash command): pass them using @@FIELD <param_name>@@ followed by a fenced "
        "code block inside "
        f"{_TOOL_START}...{_TOOL_END} so quotes/backslashes/HTML stay intact, e.g.:\n"
        f'{_TOOL_START}{{"name":"Write","input":{{"file_path":"app.py"}}}}\n'
        "@@FIELD content@@\n"
        "```python\n"
        "print('hello')\n"
        "```\n"
        f"{_TOOL_END}\n"
        "Or answer in plain text without tool markers."
    )
