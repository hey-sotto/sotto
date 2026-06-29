"""FastAPI application for the SOTTO orchestrator.

Exposes an OpenAI-compatible surface:

- GET  /health                 Liveness and version probe.
- POST /v1/chat/completions    Chat completion endpoint. Currently a stub that
                               echoes the most recent user message through the
                               agent-loop placeholder.

The agent loop and chat/project store are wired through dedicated modules so
that the HTTP layer stays thin and the placeholders can be replaced without
touching this file.
"""

from __future__ import annotations

import logging

from fastapi import FastAPI, HTTPException

from orchestrator.__about__ import __version__
from orchestrator.agent import run_agent_turn
from orchestrator.config import Settings
from orchestrator.schemas import (
    ChatCompletionChoice,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    Usage,
)
from orchestrator.store import InMemoryChatStore, Message

logger = logging.getLogger(__name__)

# The single typed configuration layer. Resolved once at import from the
# environment (and an optional .env), per docs/specs/config-and-secrets.md.
settings = Settings()

app = FastAPI(
    title="SOTTO Orchestrator",
    version=__version__,
    summary="OpenAI-compatible orchestration surface for SOTTO.",
)

# A process-wide store. Swap for a database-backed ChatStore in production.
# The SQLite/Postgres store selector (issue #69) reads settings.database_url.
store = InMemoryChatStore()


@app.get("/health")
async def health() -> dict[str, str]:
    """Report service liveness and version.

    Returns:
        A mapping with the service status and current package version.
    """
    return {"status": "ok", "version": __version__}


@app.post("/v1/chat/completions")
async def chat_completions(request: ChatCompletionRequest) -> ChatCompletionResponse:
    """Complete a chat conversation.

    This is a stub. It runs the conversation through the agent-loop placeholder,
    which echoes the most recent user message, and returns the result in the
    OpenAI chat completion response shape.

    Arguments:
        request: The chat completion request body.

    Returns:
        An OpenAI-compatible chat completion response.

    Raises:
        HTTPException: With status 400 if the request contains no messages.
    """
    if not request.messages:
        raise HTTPException(status_code=400, detail="messages must not be empty")

    history = [Message(role=m.role, content=m.content) for m in request.messages]
    reply = await run_agent_turn(history)

    prompt_tokens = sum(len(m.content.split()) for m in history)
    completion_tokens = len(reply.split())

    return ChatCompletionResponse(
        model=request.model,
        choices=[
            ChatCompletionChoice(
                index=0,
                message=ChatMessage(role="assistant", content=reply),
            )
        ],
        usage=Usage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
        ),
    )


def run() -> None:
    """Run the application with uvicorn.

    This is the entry point referenced by the ``sotto-orchestrator`` script in
    pyproject.toml. The bind address and log level come from the typed settings
    layer; with no ``.env`` this is the native local-only posture (loopback bind,
    ``info`` logging). The settings are logged in redacted form so a Postgres
    password embedded in ``DATABASE_URL`` never reaches the logs.
    """
    import uvicorn

    logging.basicConfig(level=settings.log_level.upper().replace("TRACE", "DEBUG"))
    logger.info("orchestrator configuration: %s", settings.redacted_summary())

    uvicorn.run(
        "orchestrator.main:app",
        host=settings.orch_host,
        port=settings.orch_port,
        reload=False,
    )
