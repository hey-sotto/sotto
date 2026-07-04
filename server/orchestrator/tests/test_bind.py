# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests that ``run()`` binds the loopback interface in the native default.

config-and-secrets.md section 4.5 forbids a public bind in the native default
posture: the Mac has no public surface and the iroh sidecar is the only remote
path in. ``run()`` must hand uvicorn the configured host, which defaults to
``127.0.0.1`` and is never ``0.0.0.0`` unless the environment opts in.
"""

from __future__ import annotations

from typing import Any

import pytest

from orchestrator import main


def test_run_binds_loopback_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no env override, ``run()`` binds uvicorn to ``127.0.0.1:8000``."""
    monkeypatch.delenv("SOTTO_ORCH_HOST", raising=False)
    monkeypatch.delenv("SOTTO_ORCH_PORT", raising=False)
    # run() validates the model tags at startup, so they must be set.
    monkeypatch.setenv("SOTTO_MODEL_FAST", "tag-fast")
    monkeypatch.setenv("SOTTO_MODEL_QUALITY", "tag-quality")

    captured: dict[str, Any] = {}

    def fake_uvicorn_run(app: str, *, host: str, port: int, reload: bool) -> None:
        captured["host"] = host
        captured["port"] = port

    monkeypatch.setattr("uvicorn.run", fake_uvicorn_run)

    main.run()

    assert captured["host"] == "127.0.0.1"
    assert captured["host"] != "0.0.0.0"
    assert captured["port"] == 8000


def test_run_honors_public_bind_override(monkeypatch: pytest.MonkeyPatch) -> None:
    """A container sets ``SOTTO_ORCH_HOST=0.0.0.0`` and ``run()`` honors it."""
    monkeypatch.setenv("SOTTO_ORCH_HOST", "0.0.0.0")
    monkeypatch.setenv("SOTTO_ORCH_PORT", "8000")
    monkeypatch.setenv("SOTTO_MODEL_FAST", "tag-fast")
    monkeypatch.setenv("SOTTO_MODEL_QUALITY", "tag-quality")

    captured: dict[str, Any] = {}

    def fake_uvicorn_run(app: str, *, host: str, port: int, reload: bool) -> None:
        captured["host"] = host

    monkeypatch.setattr("uvicorn.run", fake_uvicorn_run)

    main.run()

    assert captured["host"] == "0.0.0.0"
