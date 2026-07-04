# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Pydantic schemas for the OpenAI-compatible chat completions surface.

These models cover the subset of the OpenAI chat completions API that the
orchestrator currently supports. They are intentionally permissive so that
clients built against the OpenAI SDK can talk to this service unchanged.
"""

from __future__ import annotations

import time
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ChatMessage(BaseModel):
    """A single message in a chat completion request or response.

    Arguments:
        role: The author role, for example "user", "assistant", or "system".
        content: The textual content of the message.
    """

    role: str
    content: str


class StreamOptions(BaseModel):
    """Options that tune a streamed response.

    Arguments:
        include_usage: When true, the stream emits one usage-only chunk after the
            terminal chunk and before the ``[DONE]`` sentinel (api.md section 8.5).
    """

    include_usage: bool = False


class ChatCompletionRequest(BaseModel):
    """Request body for POST /v1/chat/completions.

    Unknown fields are ignored, not rejected (``extra="ignore"``), so a stock
    OpenAI SDK client may send fields this server does not implement (for example
    ``seed``, ``presence_penalty``, ``tools``) and still get a 200 (api.md
    section 5.1).

    Arguments:
        model: Model-tier alias or backend tag to use (api.md section 6).
        messages: The conversation history to complete.
        stream: When true, the response is a Server-Sent Events stream of
            ``chat.completion.chunk`` events (api.md section 8); otherwise the
            aggregated JSON response is returned.
        stream_options: Streaming knobs, honored only when ``stream`` is true.
        temperature: Sampling temperature forwarded to the backend, or None.
        top_p: Nucleus-sampling probability mass forwarded to the backend, or None.
        max_tokens: Upper bound on generated tokens, or None for the backend default.
        stop: Up to four stop sequences, a single string or a list, or None.
        project_id: SOTTO routing extension: the owning project (api.md section 7).
        chat_id: SOTTO routing extension: the target chat (api.md section 7).
    """

    model_config = ConfigDict(extra="ignore")

    model: str
    messages: list[ChatMessage]
    stream: bool = False
    stream_options: StreamOptions | None = None
    temperature: float | None = None
    top_p: float | None = None
    max_tokens: int | None = None
    stop: str | list[str] | None = None
    project_id: str | None = None
    chat_id: str | None = None


class ChatCompletionChoice(BaseModel):
    """One completion choice in a response.

    Arguments:
        index: Position of this choice in the choices list.
        message: The generated message.
        finish_reason: Why generation stopped, for example "stop".
    """

    index: int
    message: ChatMessage
    finish_reason: str = "stop"


class Usage(BaseModel):
    """Token accounting for a completion.

    Arguments:
        prompt_tokens: Tokens consumed by the prompt.
        completion_tokens: Tokens produced in the completion.
        total_tokens: Sum of prompt and completion tokens.
    """

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class ChatCompletionResponse(BaseModel):
    """Response body for POST /v1/chat/completions.

    Arguments:
        id: Unique identifier for this completion.
        object: Object type discriminator, always "chat.completion".
        created: Unix timestamp (seconds) when the completion was created.
        model: Resolved model-tier alias that produced the completion (api.md 6).
        choices: The generated choices.
        usage: Token accounting for the completion.
        system_fingerprint: Optional raw backend tag behind the resolved alias.
        project_id: SOTTO routing extension: the resolved owning project (api.md 7).
        chat_id: SOTTO routing extension: the resolved target chat (api.md 7).
    """

    id: str = Field(default_factory=lambda: f"chatcmpl-{uuid.uuid4().hex}")
    object: str = "chat.completion"
    created: int = Field(default_factory=lambda: int(time.time()))
    model: str
    choices: list[ChatCompletionChoice]
    usage: Usage = Field(default_factory=Usage)
    system_fingerprint: str | None = None
    project_id: str
    chat_id: str


# --- Projects / chats / messages REST surface (data-and-rest.md sections 3-4) ---


def _trim(value: str | None) -> str | None:
    """Strip surrounding whitespace from an optional string field.

    Arguments:
        value: The raw field value, or None.

    Returns:
        The trimmed string, or None when the input was None.
    """
    return value.strip() if value is not None else None


class ProjectCreate(BaseModel):
    """Request body for POST /v1/projects (data-and-rest.md section 4.1).

    Unknown fields are rejected (``extra="forbid"``) so a typo in a write payload
    surfaces as a 422 rather than being silently dropped (data-and-rest.md 2.3).

    Arguments:
        name: Human-readable project name, 1..200 chars after trim.
        instructions: Optional project-level system instructions.
        tool_overrides: Optional per-project tool overrides, by tool id.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    instructions: str | None = None
    tool_overrides: dict[str, bool] | None = None

    @field_validator("name", "instructions", mode="before")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        """Trim surrounding whitespace before length validation."""
        return _trim(value)


class ChatCreate(BaseModel):
    """Request body for POST /v1/chats (data-and-rest.md section 4.4).

    Arguments:
        project_id: Owning project, or None/absent for a project-less chat.
        title: Optional chat title, 0..200 chars after trim.
    """

    model_config = ConfigDict(extra="forbid")

    project_id: str | None = None
    title: str | None = Field(default=None, max_length=200)

    @field_validator("title", mode="before")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        """Trim surrounding whitespace before length validation."""
        return _trim(value)


class ProjectOut(BaseModel):
    """Response body for a project (data-and-rest.md section 3.1).

    Arguments:
        id: Server-generated uuid.
        name: Human-readable project name.
        instructions: Project-level system instructions, or null.
        tool_overrides: Per-project tool overrides, by tool id.
        created_at: Unix timestamp (seconds) when the project was created.
    """

    id: str
    name: str
    instructions: str | None
    tool_overrides: dict[str, bool]
    created_at: float


class ChatOut(BaseModel):
    """Response body for a chat's metadata (data-and-rest.md section 3.2).

    The chat object never embeds its messages; those are fetched through the
    messages endpoint so chat list and get stay bounded in size.

    Arguments:
        id: Server-generated uuid.
        project_id: Owning project, or null for a project-less chat.
        title: Chat title, or null.
        created_at: Unix timestamp (seconds) when the chat was created.
    """

    id: str
    project_id: str | None
    title: str | None
    created_at: float


class MessageOut(BaseModel):
    """Response body for a message (data-and-rest.md section 3.3).

    Arguments:
        id: Server-generated uuid.
        chat_id: The owning chat.
        role: One of system, user, assistant, tool.
        content: The textual content; may be empty, never null.
        created_at: Unix timestamp (seconds) when the message was recorded.
    """

    id: str
    chat_id: str
    role: str
    content: str
    created_at: float


class Page[ItemT](BaseModel):
    """A page of list results with an opaque cursor (data-and-rest.md 3.4).

    Arguments:
        items: The resource objects on this page, in the endpoint's ordering.
        next_cursor: Opaque cursor for the next page, or null when exhausted.
    """

    items: list[ItemT]
    next_cursor: str | None = None
