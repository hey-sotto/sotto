# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The orchestrator endpoint autobump probes (#53), read from the live agent plist."""

from __future__ import annotations

import logging
import plistlib
from collections.abc import Mapping
from pathlib import Path

import pytest

from orchestrator.eval.autobump.probe import resolve_orchestrator_endpoint

AGENT = "com.doyled-it.sotto.orchestrator.plist"
DEFAULT_SOCKET = Path("Library/Application Support/SOTTO/run/iroh.sock")


def _plist(home: Path, content: bytes) -> None:
    agents = home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True, exist_ok=True)
    (agents / AGENT).write_bytes(content)


def _env_plist(home: Path, env: Mapping[str, str]) -> None:
    _plist(home, plistlib.dumps({"EnvironmentVariables": dict(env)}))


def test_the_app_layout_has_a_socket_and_no_port(tmp_path: Path) -> None:
    _env_plist(tmp_path, {"SOTTO_SIDECAR_SOCKET": "/data/sidecar.sock"})
    port, socket = resolve_orchestrator_endpoint(tmp_path, {})
    assert (port, str(socket)) == ("8000", "/data/sidecar.sock")


def test_the_install_layout_has_both(tmp_path: Path) -> None:
    _env_plist(tmp_path, {"SOTTO_ORCH_PORT": "8123", "SOTTO_SIDECAR_SOCKET": "/d/run/iroh.sock"})
    port, socket = resolve_orchestrator_endpoint(tmp_path, {})
    assert (port, str(socket)) == ("8123", "/d/run/iroh.sock")


def test_a_missing_file_falls_back_to_the_defaults(tmp_path: Path) -> None:
    assert resolve_orchestrator_endpoint(tmp_path, {}) == ("8000", tmp_path / DEFAULT_SOCKET)


def test_missing_keys_fall_back_to_the_defaults(tmp_path: Path) -> None:
    _env_plist(tmp_path, {"OTHER": "x"})
    assert resolve_orchestrator_endpoint(tmp_path, {}) == ("8000", tmp_path / DEFAULT_SOCKET)


@pytest.mark.parametrize("content", [b"not a plist", b"<plist><array/></plist>"])
def test_a_malformed_plist_falls_back_and_logs(
    tmp_path: Path, content: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    _plist(tmp_path, content)
    with caplog.at_level(logging.WARNING):
        result = resolve_orchestrator_endpoint(tmp_path, {})
    assert result == ("8000", tmp_path / DEFAULT_SOCKET)
    assert "orchestrator plist" in caplog.text


def test_a_bad_port_falls_through_to_the_process_environment(tmp_path: Path) -> None:
    _env_plist(tmp_path, {"SOTTO_ORCH_PORT": "http"})
    port, socket = resolve_orchestrator_endpoint(
        tmp_path, {"SOTTO_ORCH_PORT": "9001", "SOTTO_SIDECAR_SOCKET": "/env.sock"}
    )
    assert (port, str(socket)) == ("9001", "/env.sock")
