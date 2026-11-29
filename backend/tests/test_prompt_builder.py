"""Unit tests for app.bridge.prompt_builder."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.bridge.prompt_builder import BuiltPrompt, build_prompt
from app.models import CountTokensRequest, MessageInput, MessagesRequest, ToolDef


def test_build_prompt_basic_string_system_and_messages() -> None:
    req = MessagesRequest(
        system="You are a concise coding assistant.",
        messages=[
            MessageInput(role="user", content="First question"),
            MessageInput(role="assistant", content="First answer"),
            MessageInput(role="user", content="Final question?"),
        ],
    )
    built = build_prompt(req)
    assert isinstance(built, BuiltPrompt)
    assert built.system_chars == len("You are a concise coding assistant.")
    assert built.n_messages == 3
    assert built.n_tools == 0
    assert built.last_user_text == "Final question?"
    assert "You are a concise coding assistant." in built.prompt_text
    assert "USER\nFirst question" in built.prompt_text
    assert "ASSISTANT\nFirst answer" in built.prompt_text
    assert "USER\nFinal question?" in built.prompt_text


def test_build_prompt_system_blocks_and_image_omission() -> None:
    req = MessagesRequest(
        system=[
            {"type": "text", "text": "Rule one."},
            {"type": "text", "text": "Rule two."},
        ],
        messages=[
            MessageInput(
                role="user",
                content=[
                    {"type": "text", "text": "Look at this screenshot:"},
                    {
                        "type": "image",
                        "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"},
                    },
                ],
            )
        ],
    )
    built = build_prompt(req)
    assert built.system_chars == len("Rule one.\n\nRule two.")
    assert "Rule one." in built.prompt_text
    assert "Rule two." in built.prompt_text
    assert "[image omitted]" in built.prompt_text
    assert "AAAA" not in built.prompt_text
    assert built.last_user_text == "Look at this screenshot:"


def test_build_prompt_tools_and_protocol_instructions() -> None:
    tools = [
        ToolDef(
            name="read_file",
            description="Read a file from disk",
            input_schema={
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        ),
        ToolDef(
            name="list_dir",
            description="List directory contents",
            input_schema={
                "type": "object",
                "properties": {"dir": {"type": "string"}},
                "required": ["dir"],
            },
        ),
    ]
    req = MessagesRequest(
        messages=[MessageInput(role="user", content="Read main.py and list .")],
        tools=tools,
        tool_choice={"type": "auto"},
    )
    built = build_prompt(req)
    assert built.n_tools == 2
    assert "@@TOOL_CALL@@" in built.prompt_text
    assert "@@END@@" in built.prompt_text
    assert "Multiple tool calls in a single response are allowed" in built.prompt_text
    assert "read_file" in built.prompt_text
    assert "list_dir" in built.prompt_text
    assert "Tool choice constraint" in built.prompt_text


def test_build_prompt_tool_use_and_tool_result_truncation() -> None:
    long_output = ("HEAD_" * 100) + ("M" * 500) + ("_TAIL" * 100)
    assert len(long_output) > 200

    req = MessagesRequest(
        messages=[
            MessageInput(role="user", content="Inspect log"),
            MessageInput(
                role="assistant",
                content=[
                    {"type": "text", "text": "Checking file."},
                    {
                        "type": "tool_use",
                        "id": "toolu_abc123",
                        "name": "read_file",
                        "input": {"path": "app.log"},
                    },
                ],
            ),
            MessageInput(
                role="user",
                content=[
                    {
                        "type": "tool_result",
                        "tool_use_id": "toolu_abc123",
                        "is_error": True,
                        "content": [
                            {"type": "text", "text": long_output},
                            {"type": "image", "source": {"type": "base64", "data": "XYZ"}},
                        ],
                    }
                ],
            ),
        ]
    )

    max_chars = 200
    built = build_prompt(req, max_tool_result_chars=max_chars)
    assert "[Tool Use id=toolu_abc123 name=read_file]" in built.prompt_text
    assert "[Tool Result tool_use_id=toolu_abc123 error=true]" in built.prompt_text
    assert "[truncated " in built.prompt_text
    # Check head (60% = 120 chars) and tail (40% = 80 chars) of flattened content
    flattened = f"{long_output}\n[image omitted]"
    expected_head = flattened[:120]
    expected_tail = flattened[-80:]
    expected_omitted = len(flattened) - 200
    assert expected_head in built.prompt_text
    assert expected_tail in built.prompt_text
    assert f"...[truncated {expected_omitted} chars]..." in built.prompt_text
    assert "tool_result toolu_abc123" in built.last_user_text


def test_build_prompt_does_not_truncate_under_limit_and_handles_count_tokens_req() -> None:
    req = CountTokensRequest(
        system="Sys",
        messages=[MessageInput(role="user", content="Short prompt")],
        tools=[ToolDef(name="echo", description="Echo", input_schema={"type": "object"})],
    )
    built = build_prompt(req, max_tool_result_chars=100)
    assert built.n_tools == 1
    assert built.n_messages == 1
    assert built.last_user_text == "Short prompt"
    assert "Short prompt" in built.prompt_text


def test_empty_messages_rejected_by_request_models() -> None:
    with pytest.raises(ValidationError):
        MessagesRequest(messages=[])
    with pytest.raises(ValidationError):
        CountTokensRequest(messages=[])


def test_build_prompt_compacts_history_and_huge_system_to_fit_budget() -> None:
    huge_file = "x = 1\n" * 4000  # ~24KB
    huge_result = "LINE\n" * 3000  # ~15KB
    messages: list[MessageInput] = [
        MessageInput(role="user", content="Build a complete web app in D:/webapp"),
        MessageInput(
            role="assistant",
            content=[
                {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": "Write",
                    "input": {"file_path": "D:/webapp/app.py", "content": huge_file},
                }
            ],
        ),
        MessageInput(
            role="user",
            content=[
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_1",
                    "content": huge_result,
                }
            ],
        ),
        MessageInput(role="assistant", content="Wrote app.py cleanly."),
        MessageInput(role="user", content="Now add styles.css"),
        MessageInput(role="assistant", content="Adding styles.css next."),
        MessageInput(role="user", content="Make sure responsive grid works"),
    ]
    huge_system = ("SYSTEM_HEAD_RULE\n" * 2000) + ("SYSTEM_TAIL_RULE\n" * 2000)
    req = MessagesRequest(
        system=huge_system,
        messages=messages,
        tools=[
            ToolDef(
                name="Write",
                description="Write file",
                input_schema={"type": "object", "properties": {"file_path": {"type": "string"}}},
            )
        ],
    )
    built = build_prompt(req, max_tool_result_chars=12000, max_prompt_chars=18000)
    assert built.system_chars == len(huge_system.strip())
    assert len(built.prompt_text) <= 20000
    assert "Build a complete web app in D:/webapp" in built.prompt_text
    assert "Make sure responsive grid works" in built.prompt_text
    assert "SYSTEM_HEAD_RULE" in built.prompt_text
    assert "SYSTEM_TAIL_RULE" in built.prompt_text
    assert "@@FIELD <param_name>@@" in built.prompt_text
    assert "batch independent Read/Write/Edit" in built.prompt_text
    assert "AGENT MODE:" in built.prompt_text
    assert "NEVER call Edit on a file unless you already read" in built.prompt_text
