"""Shared Pydantic models and frozen API contracts for WebChat Bridge."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

BridgeState = Literal["starting", "ready", "logged_out", "captcha", "rate_limited", "error"]
JobStatus = Literal["queued", "running", "done", "failed", "cancelled"]
ConversationMode = Literal["new_chat", "reuse"]
StorageBackendType = Literal["drive", "local", "s3"]
StopReason = Literal["end_turn", "tool_use", "max_tokens", "stop_sequence"]


class ToolDef(BaseModel):
    name: str
    description: str | None = ""
    input_schema: dict[str, Any] | None = Field(
        default_factory=lambda: {"type": "object", "properties": {}}
    )
    type: str | None = None


class MessageInput(BaseModel):
    role: Literal["user", "assistant", "system", "developer"]
    content: str | list[dict[str, Any]]


class MessagesRequest(BaseModel):
    model: str = "web-bridge"
    max_tokens: int = Field(default=4096, ge=1)
    system: str | list[dict[str, Any]] | None = None
    messages: list[MessageInput] = Field(..., min_length=1)
    tools: list[ToolDef] | None = None
    tool_choice: dict[str, Any] | str | None = None
    stream: bool = False
    temperature: float | None = None
    stop_sequences: list[str] | None = None
    metadata: dict[str, Any] | None = None


class CountTokensRequest(BaseModel):
    model: str = "web-bridge"
    system: str | list[dict[str, Any]] | None = None
    messages: list[MessageInput] = Field(..., min_length=1)
    tools: list[ToolDef] | None = None


class AnthropicErrorDetail(BaseModel):
    type: str
    message: str


class AnthropicErrorResponse(BaseModel):
    type: Literal["error"] = "error"
    error: AnthropicErrorDetail


class RequestSummary(BaseModel):
    system_chars: int = 0
    n_messages: int = 0
    n_tools: int = 0
    last_user_text: str = ""


class LogRecord(BaseModel):
    id: str
    ts: str
    client_ip_hash: str
    model: str
    request: RequestSummary
    prompt_chars: int
    full_prompt: str | None = None
    reply_text: str = ""
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    stop_reason: str = "end_turn"
    tokens_est: dict[str, int] = Field(default_factory=lambda: {"input": 0, "output": 0})
    latency_ms: int = 0
    status: Literal["done", "failed", "cancelled"] = "done"
    error: str | None = None


class RuntimeConfig(BaseModel):
    reply_timeout_seconds: int = Field(default=180, ge=10, le=900)
    reply_stable_seconds: float = Field(default=1.5, ge=0.2, le=30.0)
    conversation_mode: ConversationMode = "new_chat"
    log_full_prompts: bool = False
    max_tool_result_chars: int = Field(default=12000, ge=500, le=200000)
    max_prompt_chars: int = Field(default=48000, ge=4000, le=500000)
    target_site: str = "chatgpt"


class RuntimeConfigPatch(BaseModel):
    reply_timeout_seconds: int | None = Field(default=None, ge=10, le=900)
    reply_stable_seconds: float | None = Field(default=None, ge=0.2, le=30.0)
    conversation_mode: ConversationMode | None = None
    log_full_prompts: bool | None = None
    max_tool_result_chars: int | None = Field(default=None, ge=500, le=200000)
    max_prompt_chars: int | None = Field(default=None, ge=4000, le=500000)
    target_site: str | None = None


class CurrentJobInfo(BaseModel):
    id: str
    status: JobStatus
    queued_at: str
    started_at: str | None = None
    elapsed_ms: int = 0


class StorageSyncStatus(BaseModel):
    backend: str
    last_sync_at: str | None = None
    last_sync_status: str = "idle"
    last_error: str | None = None
    dirty: bool = False
    target_url: str | None = None
    file_id: str | None = None


class AdminStatusResponse(BaseModel):
    bridge_state: BridgeState
    paused: bool
    queue_length: int
    current_job: CurrentJobInfo | None = None
    uptime_seconds: float
    browser_alive: bool
    last_successful_reply_at: str | None = None
    last_error: str | None = None
    drive_sync: StorageSyncStatus
    version: str
    mock_mode: bool = False
    target_site: str | None = None
    ext_version: str | None = None


class BridgeEvent(BaseModel):
    id: str
    ts: str
    type: str
    data: dict[str, Any] = Field(default_factory=dict)
