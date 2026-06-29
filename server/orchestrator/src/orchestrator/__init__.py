"""SOTTO orchestrator package.

A FastAPI service that exposes an OpenAI-compatible HTTP surface, plus
placeholders for the agent loop and a chat/project store interface.
"""

from orchestrator.__about__ import __version__
from orchestrator.config import Settings

__all__ = ["Settings", "__version__"]
