"""Unit tests for app.bridge.tool_protocol."""

from __future__ import annotations

import re

from app.bridge.tool_protocol import ParsedReply, build_correction_prompt, parse_reply
from app.models import ToolDef


def _sample_tools() -> list[ToolDef]:
    return [
        ToolDef(
            name="read_file",
            description="Read file",
            input_schema={
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
                "additionalProperties": False,
            },
        ),
        ToolDef(
            name="add_numbers",
            description="Add two integers",
            input_schema={
                "type": "object",
                "properties": {
                    "a": {"type": "integer"},
                    "b": {"type": "integer"},
                },
                "required": ["a", "b"],
            },
        ),
    ]


def test_parse_plain_text_reply() -> None:
    parsed = parse_reply("Hello! Everything looks good.", _sample_tools())
    assert isinstance(parsed, ParsedReply)
    assert parsed.stop_reason == "end_turn"
    assert parsed.tool_calls == []
    assert parsed.validation_errors == []
    assert parsed.content_blocks == [{"type": "text", "text": "Hello! Everything looks good."}]


def test_parse_ignores_tool_markers_when_tools_empty_or_none() -> None:
    raw = 'Sure:\n@@TOOL_CALL@@{"name":"read_file","input":{"path":"/etc/passwd"}}@@END@@'
    for tools in (None, []):
        parsed = parse_reply(raw, tools)
        assert parsed.stop_reason == "end_turn"
        assert parsed.tool_calls == []
        assert parsed.validation_errors == []
        assert parsed.content_blocks == [{"type": "text", "text": raw}]


def test_parse_single_and_multiple_tool_calls_with_prose() -> None:
    raw = (
        "Let me read the file and compute the sum.\n"
        '@@TOOL_CALL@@{"name": "read_file", "input": {"path": "README.md"}}@@END@@\n'
        "Also adding numbers:\n"
        '@@TOOL_CALL@@{"name": "add_numbers", "input": {"a": 2, "b": 3}}@@END@@\n'
        "Done requesting tools."
    )
    parsed = parse_reply(raw, _sample_tools())
    assert parsed.validation_errors == []
    assert parsed.stop_reason == "tool_use"
    assert len(parsed.tool_calls) == 2

    assert parsed.tool_calls[0]["name"] == "read_file"
    assert parsed.tool_calls[0]["input"] == {"path": "README.md"}
    assert re.fullmatch(r"toolu_[0-9a-f]{24}", parsed.tool_calls[0]["id"])

    assert parsed.tool_calls[1]["name"] == "add_numbers"
    assert parsed.tool_calls[1]["input"] == {"a": 2, "b": 3}
    assert re.fullmatch(r"toolu_[0-9a-f]{24}", parsed.tool_calls[1]["id"])
    assert parsed.tool_calls[0]["id"] != parsed.tool_calls[1]["id"]

    assert [b["type"] for b in parsed.content_blocks] == [
        "text",
        "tool_use",
        "text",
        "tool_use",
        "text",
    ]
    assert parsed.content_blocks[0]["text"] == "Let me read the file and compute the sum."
    assert parsed.content_blocks[2]["text"] == "Also adding numbers:"
    assert parsed.content_blocks[4]["text"] == "Done requesting tools."


def test_parse_ignores_fenced_code_blocks_but_parses_top_level() -> None:
    raw = (
        "Here is an example you should NOT execute:\n"
        "```json\n"
        '@@TOOL_CALL@@{"name": "read_file", "input": {"path": "secret.env"}}@@END@@\n'
        "```\n"
        'Inline example ```@@TOOL_CALL@@{"name":"read_file","input":{"path":"x"}}@@END@@``` too.\n'
        "Now here is the real call:\n"
        '@@TOOL_CALL@@{"name": "read_file", "input": {"path": "app.py"}}@@END@@'
    )
    parsed = parse_reply(raw, _sample_tools())
    assert parsed.validation_errors == []
    assert parsed.stop_reason == "tool_use"
    assert len(parsed.tool_calls) == 1
    assert parsed.tool_calls[0]["input"] == {"path": "app.py"}
    assert parsed.content_blocks[0]["type"] == "text"
    assert "secret.env" in parsed.content_blocks[0]["text"]


def test_parse_ignores_tilde_fenced_code_blocks_but_parses_top_level() -> None:
    raw = (
        "Example in a CommonMark tilde fence:\n"
        "~~~~markdown\n"
        "```\n"
        '@@TOOL_CALL@@{"name": "read_file", "input": {"path": "fenced.env"}}@@END@@\n'
        "```\n"
        "~~~~\n"
        "And a 3-tilde fence:\n"
        "~~~\n"
        '@@TOOL_CALL@@{"name": "read_file", "input": {"path": "also_fenced.env"}}@@END@@\n'
        "~~~\n"
        '@@TOOL_CALL@@{"name": "read_file", "input": {"path": "real.py"}}@@END@@'
    )
    parsed = parse_reply(raw, _sample_tools())
    assert parsed.validation_errors == []
    assert parsed.stop_reason == "tool_use"
    assert len(parsed.tool_calls) == 1
    assert parsed.tool_calls[0]["input"] == {"path": "real.py"}
    assert "fenced.env" in parsed.content_blocks[0]["text"]
    assert "also_fenced.env" in parsed.content_blocks[0]["text"]


def test_parse_validation_errors_collected() -> None:
    tools = _sample_tools()

    # Invalid JSON
    p1 = parse_reply('@@TOOL_CALL@@{"name": "read_file", bad}@@END@@', tools)
    assert p1.stop_reason == "end_turn"
    assert p1.tool_calls == []
    assert len(p1.validation_errors) == 1
    assert "invalid JSON" in p1.validation_errors[0]

    # Unknown tool
    p2 = parse_reply('@@TOOL_CALL@@{"name": "rm_rf", "input": {}}@@END@@', tools)
    assert p2.stop_reason == "end_turn"
    assert len(p2.validation_errors) == 1
    assert "unknown tool 'rm_rf'" in p2.validation_errors[0]

    # Schema mismatch (missing required 'b', wrong type for 'a')
    p3 = parse_reply('@@TOOL_CALL@@{"name": "add_numbers", "input": {"a": "nope"}}@@END@@', tools)
    assert p3.stop_reason == "end_turn"
    assert len(p3.validation_errors) == 1
    assert "JSON Schema validation" in p3.validation_errors[0]

    # Non-dict input
    p4 = parse_reply('@@TOOL_CALL@@{"name": "read_file", "input": ["a"]}@@END@@', tools)
    assert len(p4.validation_errors) == 1
    assert "'input' must be a JSON object" in p4.validation_errors[0]

    # Unclosed marker
    p5 = parse_reply('@@TOOL_CALL@@{"name": "read_file", "input": {"path": "a"}}', tools)
    assert p5.stop_reason == "end_turn"
    assert len(p5.validation_errors) == 1
    assert "Unclosed @@TOOL_CALL@@" in p5.validation_errors[0]


def test_build_correction_prompt_with_and_without_tools() -> None:
    p_no_tools = build_correction_prompt(["Bad JSON"])
    assert "Bad JSON" in p_no_tools
    assert "@@TOOL_CALL@@" in p_no_tools

    p_with_tools = build_correction_prompt(["Unknown tool"], _sample_tools())
    assert "Unknown tool" in p_with_tools
    assert "read_file" in p_with_tools
    assert "add_numbers" in p_with_tools


def test_parse_fenced_field_blocks_preserve_raw_code_and_nested_end_markers() -> None:
    tools = [
        ToolDef(
            name="Write",
            description="Write a file",
            input_schema={
                "type": "object",
                "properties": {
                    "file_path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["file_path", "content"],
            },
        ),
        ToolDef(
            name="Edit",
            description="Edit a file",
            input_schema={
                "type": "object",
                "properties": {
                    "file_path": {"type": "string"},
                    "old_string": {"type": "string"},
                    "new_string": {"type": "string"},
                },
                "required": ["file_path", "old_string", "new_string"],
            },
        ),
    ]
    raw = (
        '@@TOOL_CALL@@{"name":"Write","input":{"file_path":"D:/app/main.py"}}\n'
        "@@FIELD content@@\n"
        "```python\n"
        'if __name__ == "__main__":\n'
        '    print("Hello \\"world\\" @@END@@")\n'
        "```\n"
        "@@END@@\n"
        '@@TOOL_CALL@@{"name":"Write","input":{"file_path":"D:/app/README.md"}}\n'
        "@@FIELD content@@\n"
        "````markdown\n"
        "# Demo\n\n"
        "```bash\n"
        "npm run dev\n"
        "```\n"
        "````\n"
        "@@END@@\n"
        '@@TOOL_CALL@@{"name":"Edit","input":{"file_path":"D:/app/index.html"}}\n'
        "@@FIELD old_string@@\n"
        "```html\n"
        '<div class="old">Hi</div>\n'
        "```\n"
        "@@FIELD new_string@@\n"
        "```html\n"
        '<div class="new">Hello</div>\n'
        "```\n"
        "@@END@@"
    )
    parsed = parse_reply(raw, tools)
    assert parsed.validation_errors == []
    assert parsed.stop_reason == "tool_use"
    assert len(parsed.tool_calls) == 3

    assert parsed.tool_calls[0]["name"] == "Write"
    assert parsed.tool_calls[0]["input"]["file_path"] == "D:/app/main.py"
    assert parsed.tool_calls[0]["input"]["content"] == (
        'if __name__ == "__main__":\n    print("Hello \\"world\\" @@END@@")'
    )

    assert parsed.tool_calls[1]["name"] == "Write"
    assert parsed.tool_calls[1]["input"]["content"] == "# Demo\n\n```bash\nnpm run dev\n```"

    assert parsed.tool_calls[2]["name"] == "Edit"
    assert parsed.tool_calls[2]["input"] == {
        "file_path": "D:/app/index.html",
        "old_string": '<div class="old">Hi</div>',
        "new_string": '<div class="new">Hello</div>',
    }
