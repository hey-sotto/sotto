# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""SOTTO orchestrator package.

A FastAPI service that exposes an OpenAI-compatible HTTP surface, plus
placeholders for the agent loop and a chat/project store interface.
"""

from orchestrator.__about__ import __version__

__all__ = ["__version__"]
