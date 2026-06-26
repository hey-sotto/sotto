"""SOTTO orchestrator package.

A FastAPI service that exposes an OpenAI-compatible HTTP surface, plus
placeholders for the agent loop and a chat/project store interface.
"""

from orchestrator.__about__ import __version__

__all__ = ["__version__"]
