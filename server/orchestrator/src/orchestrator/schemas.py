"""Pydantic schemas for the OpenAI-compatible chat completions surface.

These models cover the subset of the OpenAI chat completions API that the
orchestrator currently supports. They are intentionally permissive so that
clients built against the OpenAI SDK can talk to this service unchanged.
"""

from __future__ import annotations

import time
import uuid

from pydantic import BaseModel, Field


class ChatMessage(BaseModel):
    """A single message in a chat completion request or response.

    Arguments:
        role: The author role, for example "user", "assistant", or "system".
        content: The textual content of the message.
    """

    role: str
    content: str


class ChatCompletionRequest(BaseModel):
    """Request body for POST /v1/chat/completions.

    Arguments:
        model: Identifier of the model to use.
        messages: The conversation history to complete.
        stream: Whether the client requested a streamed response. Streaming is
            not yet implemented, so only the non-streamed path is honored.
    """

    model: str
    messages: list[ChatMessage]
    stream: bool = False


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
        model: Identifier of the model that produced the completion.
        choices: The generated choices.
        usage: Token accounting for the completion.
    """

    id: str = Field(default_factory=lambda: f"chatcmpl-{uuid.uuid4().hex}")
    object: str = "chat.completion"
    created: int = Field(default_factory=lambda: int(time.time()))
    model: str
    choices: list[ChatCompletionChoice]
    usage: Usage = Field(default_factory=Usage)
