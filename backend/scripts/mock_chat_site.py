"""Deterministic mock WebChat server for local development, CI, and Playwright tests."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import re
import socket
import threading
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

MockMode = Literal[
    "ready",
    "logged_out",
    "captcha",
    "rate_limited",
    "error",
    "slow",
    "malformed_tool",
]


class SetStateRequest(BaseModel):
    mode: MockMode = "ready"
    reply_override: str | None = None
    delay_ms: int | None = None


@dataclass
class MockRuntimeState:
    mode: MockMode = "ready"
    reply_override: str | None = None
    delay_ms: int | None = None
    turn_count: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)


def _extract_last_user_segment(prompt: str) -> str:
    """Return the latest USER block from prompt_builder output, or the full prompt."""
    marker = "### USER\n"
    idx = prompt.rfind(marker)
    segment = prompt[idx + len(marker) :] if idx != -1 else prompt
    for stop_marker in ("\n\n### ASSISTANT\n", "\n\n## Your Turn\n"):
        stop_idx = segment.find(stop_marker)
        if stop_idx != -1:
            segment = segment[:stop_idx]
    return segment.strip()


def _extract_declared_tools(prompt: str) -> list[dict[str, Any]]:
    """Parse tool schemas JSON embedded by prompt_builder.py."""
    start_marker = "You have access to the following tools (JSON Schemas):\n"
    end_marker = "\n\nSTRICT TOOL CALL FORMAT:"
    start = prompt.find(start_marker)
    if start == -1:
        return []
    start += len(start_marker)
    end = prompt.find(end_marker, start)
    if end == -1:
        return []
    raw_json = prompt[start:end].strip()
    try:
        parsed = json.loads(raw_json)
        if isinstance(parsed, list):
            return [t for t in parsed if isinstance(t, dict) and "name" in t]
    except json.JSONDecodeError:
        return []
    return []


def _synthesize_value(prop_name: str, schema: dict[str, Any], user_text: str) -> Any:
    """Build a schema-valid deterministic field value for a mock tool call."""
    if "default" in schema:
        return schema["default"]
    enum_vals = schema.get("enum")
    if isinstance(enum_vals, list) and enum_vals:
        return enum_vals[0]

    prop_type = schema.get("type", "string")
    if isinstance(prop_type, list):
        prop_type = next((t for t in prop_type if t != "null"), "string")

    if prop_type == "integer":
        minimum = schema.get("minimum")
        return int(minimum) if isinstance(minimum, (int, float)) else 1
    if prop_type == "number":
        minimum = schema.get("minimum")
        return float(minimum) if isinstance(minimum, (int, float)) else 1.0
    if prop_type == "boolean":
        return True
    if prop_type == "array":
        items_schema = schema.get("items")
        if isinstance(items_schema, dict):
            return [_synthesize_value(f"{prop_name}_item", items_schema, user_text)]
        return []
    if prop_type == "object":
        return _synthesize_input(schema, user_text)

    # String heuristics based on property name and user prompt
    quoted = re.findall(r"[\"']([^\"']+)[\"']", user_text)
    lowered_name = prop_name.lower()
    if any(k in lowered_name for k in ("path", "file", "filename")):
        return quoted[0] if quoted else "README.md"
    if any(k in lowered_name for k in ("cmd", "command", "script")):
        return quoted[0] if quoted else "echo ok"
    if any(k in lowered_name for k in ("expr", "expression", "formula")):
        return "2 + 2"
    if any(k in lowered_name for k in ("query", "search", "pattern", "q")):
        return quoted[0] if quoted else "WebChat"
    if any(k in lowered_name for k in ("city", "location")):
        return "San Francisco"
    if any(k in lowered_name for k in ("text", "message", "content", "input", "value")):
        return user_text[:120] or "hello"
    return quoted[0] if quoted else f"mock_{prop_name}"


def _synthesize_input(input_schema: dict[str, Any], user_text: str) -> dict[str, Any]:
    """Construct a valid JSON object matching the tool's JSON Schema."""
    props = input_schema.get("properties")
    if not isinstance(props, dict):
        return {}
    required = input_schema.get("required")
    req_set = set(required) if isinstance(required, list) else set()
    result: dict[str, Any] = {}
    for prop_name, prop_schema in props.items():
        if not isinstance(prop_schema, dict):
            continue
        if prop_name in req_set or len(result) == 0:
            result[prop_name] = _synthesize_value(prop_name, prop_schema, user_text)
    return result


def _choose_tool(tools: list[dict[str, Any]], user_text: str) -> dict[str, Any]:
    """Select the most relevant declared tool for the user's request."""
    lowered = user_text.lower()
    for tool in tools:
        if str(tool["name"]).lower() in lowered:
            return tool

    keyword_map = [
        (("bash", "shell", "exec", "run", "command", "test"), ("bash", "exec", "run", "command")),
        (("read", "open", "view", "file"), ("read", "file", "cat")),
        (("list", "ls", "dir", "find"), ("list", "ls", "glob", "find")),
        (("calc", "calculate", "math", "add", "sum"), ("calc", "math")),
        (("echo", "repeat"), ("echo",)),
        (("weather", "forecast"), ("weather",)),
    ]
    for user_kws, tool_kws in keyword_map:
        if any(uk in lowered for uk in user_kws):
            for tool in tools:
                tname = str(tool["name"]).lower()
                if any(tk in tname for tk in tool_kws):
                    return tool
    return tools[0]


def generate_mock_reply(prompt: str, mode: MockMode = "ready") -> str:
    """Deterministically compute a mock reply for plain text or tool-use turns."""
    last_user = _extract_last_user_segment(prompt)

    if mode == "malformed_tool":
        return '@@TOOL_CALL@@{"name": "unknown_tool_xyz", "input": "invalid"}@@END@@'

    # Explicit directive overrides in the latest user message
    resp_match = re.search(r"MOCK_RESPONSE:([^\n\r]+)", last_user)
    if resp_match:
        return resp_match.group(1).strip()

    tool_json_match = re.search(r"MOCK_TOOL_JSON:([^\n\r]+)", last_user)
    if tool_json_match:
        return f"@@TOOL_CALL@@{tool_json_match.group(1).strip()}@@END@@"

    tools = _extract_declared_tools(prompt)

    mock_tool_match = re.search(r"MOCK_TOOL:([A-Za-z0-9_.-]+)", last_user)
    if mock_tool_match:
        requested_name = mock_tool_match.group(1).strip()
        tool_def = next((t for t in tools if t.get("name") == requested_name), None)
        schema = tool_def.get("input_schema", {}) if tool_def else {}
        payload = {"name": requested_name, "input": _synthesize_input(schema, last_user)}
        return f"@@TOOL_CALL@@{json.dumps(payload, ensure_ascii=False)}@@END@@"

    # Follow-up turn after tool execution -> summarize tool_result in plain text (end_turn)
    if any(
        marker in last_user
        for marker in ("[Tool Result", "[TOOL_RESULT]", "tool_result")
    ):
        cleaned = re.sub(r"\[Tool Result[^\]]*\]\s*", "", last_user).strip()
        snippet = cleaned[:200] if cleaned else "ok"
        return f"Completed based on tool result: {snippet}"

    # Correction retry prompt -> emit valid tool call if tools are declared
    if (
        "Your previous tool call could not be parsed" in prompt
        and tools
    ):
        chosen = tools[0]
        payload = {
            "name": chosen["name"],
            "input": _synthesize_input(chosen.get("input_schema", {}), last_user),
        }
        return f"@@TOOL_CALL@@{json.dumps(payload, ensure_ascii=False)}@@END@@"

    # Initial tool-use turn when tools are declared and user requests an action
    if tools and "@@TOOL_CALL@@" in prompt:
        lowered = last_user.lower()
        action_words = (
            "tool",
            "read",
            "write",
            "edit",
            "list",
            "ls",
            "find",
            "grep",
            "search",
            "check",
            "run",
            "exec",
            "bash",
            "shell",
            "test",
            "calculate",
            "calc",
            "weather",
            "echo",
            "file",
            "dir",
            "inspect",
            "get",
        )
        has_tool_name = any(str(t["name"]).lower() in lowered for t in tools)
        has_action = any(word in lowered for word in action_words)
        has_forced_choice = "Tool choice constraint:" in prompt
        if has_tool_name or has_action or has_forced_choice:
            chosen = _choose_tool(tools, last_user)
            payload = {
                "name": chosen["name"],
                "input": _synthesize_input(chosen.get("input_schema", {}), last_user),
            }
            return (
                f"Using tool {chosen['name']}.\n"
                f"@@TOOL_CALL@@{json.dumps(payload, ensure_ascii=False)}@@END@@"
            )

    summary = last_user if last_user else prompt.strip()
    return f"Mock reply: {summary[:200]}"


_HTML_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>WebChat Bridge — Mock Chat</title>
  <style>
    body {
      font-family: system-ui, sans-serif;
      max-width: 760px;
      margin: 2rem auto;
      padding: 0 1rem;
    }
    .banner {
      display: none;
      padding: 0.75rem 1rem;
      border-radius: 6px;
      margin-bottom: 1rem;
      font-weight: 600;
    }
    #logged-out-banner { background: #fef3c7; color: #92400e; border: 1px solid #f59e0b; }
    #captcha-challenge { background: #fee2e2; color: #991b1b; border: 1px solid #ef4444; }
    #rate-limit-banner { background: #ffedd5; color: #9a3412; border: 1px solid #f97316; }
    #error-banner { background: #fecaca; color: #7f1d1d; border: 1px solid #dc2626; }
    #chat-log {
      border: 1px solid #d1d5db;
      border-radius: 8px;
      padding: 1rem;
      min-height: 220px;
      margin-bottom: 1rem;
    }
    .user-message {
      background: #eff6ff;
      padding: 0.5rem 0.75rem;
      border-radius: 6px;
      margin-bottom: 0.5rem;
      white-space: pre-wrap;
    }
    .assistant-message {
      background: #f3f4f6;
      padding: 0.5rem 0.75rem;
      border-radius: 6px;
      margin-bottom: 0.75rem;
      white-space: pre-wrap;
    }
    .controls { display: flex; gap: 0.5rem; align-items: flex-end; }
    #prompt-input { flex: 1; min-height: 70px; padding: 0.5rem; font-family: inherit; }
    button { padding: 0.5rem 0.9rem; cursor: pointer; }
    #stop-button {
      display: none;
      background: #dc2626;
      color: white;
      border: none;
      border-radius: 4px;
    }
  </style>
</head>
<body>
  <h1>Mock WebChat</h1>
  <div id="logged-out-banner" class="banner" data-state="logged_out">
    Session logged out. Please sign in to continue.
  </div>
  <div id="captcha-challenge" class="banner" data-state="captcha">
    Verify you are human (Mock CAPTCHA challenge).
  </div>
  <div id="rate-limit-banner" class="banner" data-state="rate_limited">
    Too many requests. Rate limit reached.
  </div>
  <div id="error-banner" class="banner" data-state="error">
    Something went wrong generating a response.
  </div>

  <div id="chat-shell">
    <div style="margin-bottom: 0.75rem;">
      <button id="new-chat-button" data-testid="new-chat-button" type="button">New chat</button>
    </div>
    <div id="chat-log"></div>
    <div class="controls">
      <textarea
        id="prompt-input"
        data-testid="prompt-input"
        placeholder="Send a message..."
      ></textarea>
      <button id="send-button" data-testid="send-button" type="button">Send</button>
      <button id="stop-button" data-testid="stop-button" type="button">Stop</button>
    </div>
  </div>

  <script>
    const chatLog = document.getElementById('chat-log');
    const promptInput = document.getElementById('prompt-input');
    const sendButton = document.getElementById('send-button');
    const newChatButton = document.getElementById('new-chat-button');
    const stopButton = document.getElementById('stop-button');
    const banners = {
      logged_out: document.getElementById('logged-out-banner'),
      captcha: document.getElementById('captcha-challenge'),
      rate_limited: document.getElementById('rate-limit-banner'),
      error: document.getElementById('error-banner'),
    };
    let activeAbort = null;

    function applyMode(mode) {
      for (const [k, el] of Object.entries(banners)) {
        el.style.display = (mode === k) ? 'block' : 'none';
      }
    }

    async function pollState() {
      try {
        const res = await fetch('/mock/state');
        if (res.ok) {
          const data = await res.json();
          applyMode(data.mode);
        }
      } catch (_) {}
    }

    setInterval(pollState, 120);
    applyMode("__INITIAL_MODE__");

    newChatButton.addEventListener('click', () => {
      if (activeAbort) { activeAbort.abort(); activeAbort = null; }
      stopButton.style.display = 'none';
      chatLog.innerHTML = '';
      promptInput.value = '';
    });

    stopButton.addEventListener('click', () => {
      if (activeAbort) {
        activeAbort.abort();
        activeAbort = null;
      }
      stopButton.style.display = 'none';
    });

    async function sendPrompt() {
      const text = promptInput.value;
      if (!text.trim()) return;
      promptInput.value = '';

      const userDiv = document.createElement('div');
      userDiv.className = 'user-message';
      userDiv.textContent = text;
      chatLog.appendChild(userDiv);

      const assistantDiv = document.createElement('div');
      assistantDiv.className = 'assistant-message';
      assistantDiv.setAttribute('data-message-author-role', 'assistant');
      assistantDiv.textContent = '';
      chatLog.appendChild(assistantDiv);

      stopButton.style.display = 'inline-block';
      activeAbort = new AbortController();

      try {
        const res = await fetch('/mock/chat', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ prompt: text }),
          signal: activeAbort.signal,
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ mode: 'error' }));
          if (err.mode) applyMode(err.mode);
          assistantDiv.remove();
          return;
        }
        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          assistantDiv.textContent += decoder.decode(value, { stream: true });
        }
        assistantDiv.textContent += decoder.decode();
      } catch (e) {
        if (e.name !== 'AbortError') {
          applyMode('error');
        }
      } finally {
        stopButton.style.display = 'none';
        activeAbort = null;
      }
    }

    sendButton.addEventListener('click', sendPrompt);
    promptInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        sendPrompt();
      }
    });
  </script>
</body>
</html>
"""


def create_app(state: MockRuntimeState | None = None) -> FastAPI:
    """Create the FastAPI application for the mock chat site."""
    runtime_state = state or MockRuntimeState()
    app = FastAPI(title="WebChat Bridge Mock Site")
    app.state.mock_state = runtime_state

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        with runtime_state.lock:
            mode = runtime_state.mode
        return HTMLResponse(_HTML_TEMPLATE.replace("__INITIAL_MODE__", mode))

    @app.get("/mock/state")
    async def get_state() -> dict[str, Any]:
        with runtime_state.lock:
            return {
                "mode": runtime_state.mode,
                "turn_count": runtime_state.turn_count,
                "delay_ms": runtime_state.delay_ms,
            }

    @app.post("/mock/set-state")
    async def set_state(body: SetStateRequest) -> dict[str, Any]:
        with runtime_state.lock:
            runtime_state.mode = body.mode
            runtime_state.reply_override = body.reply_override
            runtime_state.delay_ms = body.delay_ms
            return {
                "ok": True,
                "mode": runtime_state.mode,
                "delay_ms": runtime_state.delay_ms,
            }

    @app.post("/mock/reset")
    async def reset_state() -> dict[str, Any]:
        with runtime_state.lock:
            runtime_state.mode = "ready"
            runtime_state.reply_override = None
            runtime_state.delay_ms = None
            runtime_state.turn_count = 0
        return {"ok": True, "mode": "ready"}

    @app.post("/mock/chat")
    async def mock_chat(payload: dict[str, Any]) -> Any:
        prompt = str(payload.get("prompt", ""))
        with runtime_state.lock:
            mode = runtime_state.mode
            override = runtime_state.reply_override
            delay_ms = runtime_state.delay_ms
            runtime_state.turn_count += 1

        if mode in {"logged_out", "captcha", "rate_limited", "error"}:
            return JSONResponse(
                status_code=503,
                content={"mode": mode},
                headers={"X-Mock-Mode": mode},
            )

        reply = override if override is not None else generate_mock_reply(prompt, mode=mode)
        total_ms = delay_ms if delay_ms is not None else (2500 if mode == "slow" else 180)
        chunk_count = 6
        per_chunk_s = max(0.01, (total_ms / 1000.0) / chunk_count)
        step = max(1, (len(reply) + chunk_count - 1) // chunk_count)
        chunks = [reply[i : i + step] for i in range(0, len(reply), step)] or [reply]

        async def _stream() -> AsyncIterator[bytes]:
            for chunk in chunks:
                await asyncio.sleep(per_chunk_s)
                yield chunk.encode("utf-8")

        return StreamingResponse(_stream(), media_type="text/plain; charset=utf-8")

    return app


class MockChatServer:
    """In-process threaded Uvicorn server for Playwright tests on an ephemeral port."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self.host = host
        self.requested_port = port
        self.state = MockRuntimeState()
        self.app = create_app(self.state)
        self._sock: socket.socket | None = None
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self.port: int = port

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> MockChatServer:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.host, self.requested_port))
        sock.listen(64)
        self.port = int(sock.getsockname()[1])
        self._sock = sock

        config = uvicorn.Config(
            self.app,
            host=self.host,
            port=self.port,
            log_level="warning",
            access_log=False,
        )
        server = uvicorn.Server(config)
        self._server = server

        def _run() -> None:
            server.run(sockets=[sock])

        thread = threading.Thread(target=_run, daemon=True)
        thread.start()
        self._thread = thread

        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                res = httpx.get(f"{self.url}/healthz", timeout=0.5)
                if res.status_code == 200:
                    return self
            except Exception:
                time.sleep(0.05)
        raise RuntimeError(f"MockChatServer failed to start on {self.url}")

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        if self._sock is not None:
            with contextlib.suppress(OSError):
                self._sock.close()
        self._server = None
        self._thread = None
        self._sock = None

    def set_state(self, mode: MockMode, reply_override: str | None = None) -> None:
        with self.state.lock:
            self.state.mode = mode
            self.state.reply_override = reply_override

    def reset(self) -> None:
        with self.state.lock:
            self.state.mode = "ready"
            self.state.reply_override = None
            self.state.delay_ms = None
            self.state.turn_count = 0

    def __enter__(self) -> MockChatServer:
        return self.start()

    def __exit__(self, *args: Any) -> None:
        self.stop()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the WebChat Bridge mock chat server.")
    parser.add_argument("--host", default=os.environ.get("MOCK_HOST", "127.0.0.1"))
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("MOCK_PORT", os.environ.get("PORT", "8099"))),
    )
    args = parser.parse_args()
    uvicorn.run(
        create_app(),
        host=args.host,
        port=args.port,
        log_level="info",
        access_log=False,
    )


if __name__ == "__main__":
    main()
