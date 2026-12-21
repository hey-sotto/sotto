# SPDX-License-Identifier: AGPL-3.0-only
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

    captured: dict[str, Any] = {}

    def fake_uvicorn_run(app: str, *, host: str, port: int, reload: bool, **kw: Any) -> None:
        captured.update(kw)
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

    captured: dict[str, Any] = {}

    def fake_uvicorn_run(app: str, *, host: str, port: int, reload: bool, **kw: Any) -> None:
        captured.update(kw)
        captured["host"] = host

    monkeypatch.setattr("uvicorn.run", fake_uvicorn_run)

    main.run()

    assert captured["host"] == "0.0.0.0"


def test_run_disables_the_uvicorn_access_log(monkeypatch: pytest.MonkeyPatch) -> None:
    """The access line carries the query string (``prompt``), so ``run()`` turns it off."""
    captured: dict[str, Any] = {}

    def fake_uvicorn_run(app: str, **kw: Any) -> None:
        captured.update(kw)

    monkeypatch.setattr("uvicorn.run", fake_uvicorn_run)

    main.run()

    assert captured["access_log"] is False


def test_real_server_never_logs_the_query(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    """A real uvicorn started by ``run()`` writes no line containing a request's query value."""
    import contextlib
    import socket
    import threading
    import time
    import urllib.request

    import uvicorn

    secret = "distinctive-query-secret-7f3a"
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setenv("SOTTO_ORCH_HOST", "127.0.0.1")
    monkeypatch.setenv("SOTTO_ORCH_PORT", str(port))

    servers: list[uvicorn.Server] = []
    real_config = uvicorn.Config

    def run_capturing(app: str, **kw: Any) -> None:
        server = uvicorn.Server(real_config(app=main.app, **kw))
        servers.append(server)
        server.run()

    monkeypatch.setattr("uvicorn.run", run_capturing)
    thread = threading.Thread(target=main.run, daemon=True)
    thread.start()
    for _ in range(200):
        if servers and servers[0].started:
            break
        time.sleep(0.05)
    assert servers and servers[0].started
    try:
        # The status is irrelevant, only the logs matter.
        with contextlib.suppress(Exception):
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health?prompt={secret}", timeout=5)
    finally:
        servers[0].should_exit = True
        thread.join(timeout=10)

    out = capfd.readouterr()
    assert secret not in out.out + out.err
