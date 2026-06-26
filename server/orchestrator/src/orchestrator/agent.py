"""Agent loop placeholder.

The real orchestrator will drive a multi-step agent loop here: planning,
tool invocation, and model calls against an LLM backend. For now this module
exposes a single coroutine that synchronously returns a deterministic echo so
the HTTP surface can be exercised end to end before the loop exists.
"""

from __future__ import annotations

from orchestrator.store import Message


async def run_agent_turn(messages: list[Message]) -> str:
    """Run a single agent turn over a conversation.

    This is a placeholder. It echoes the most recent user message rather than
    calling a model. Replace the body with the real planning and tool loop.

    Arguments:
        messages: The conversation so far, in chronological order.

    Returns:
        The assistant reply text.
    """
    last_user = next(
        (m.content for m in reversed(messages) if m.role == "user"),
        "",
    )
    return f"echo: {last_user}"
