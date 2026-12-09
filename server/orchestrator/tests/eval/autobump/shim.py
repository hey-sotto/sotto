# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Shared recorded-response shim for the GitHub tests (#53): a recording transport and a git runner.

Nothing here touches the network or runs git.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from orchestrator.eval.autobump.github import GitHub, RawResponse
from orchestrator.eval.autobump.runner import RunResult
from orchestrator.eval.autobump.token import Secret

TOKEN_VALUE = "github_pat_FAKEFAKEFAKE_0123456789"
REPO = "/repos/hey-sotto/sotto"
API = "https://api.github.com"
REPO_FULL = {"full_name": "hey-sotto/sotto"}
EXPIRY = {"github-authentication-token-expiration": "2027-03-01 00:00:00 UTC"}

Handler = Callable[[str, str, dict[str, Any] | None], tuple[int, Any]]


class RecordingTransport:
    """Records every request and answers from a handler. Never touches the network."""

    def __init__(self, handler: Handler | None = None, headers: Mapping[str, str] | None = None):
        self.handler = handler or self.default
        self.headers = dict(EXPIRY if headers is None else headers)
        self.calls: list[tuple[str, str, dict[str, str], bytes | None]] = []
        self._next = 100

    def default(self, method: str, path: str, body: dict[str, Any] | None) -> tuple[int, Any]:
        if method == "POST" and path.endswith("/pulls"):
            self._next += 1
            return 201, {"number": self._next, "html_url": f"https://example.invalid/{self._next}"}
        tail = path.rsplit("/pulls/", 1)[-1]
        if method == "GET" and "/pulls/" in path and tail.isdigit():
            return 200, {
                "number": int(tail),
                "state": "open",
                "html_url": f"https://example.invalid/{tail}",
            }
        if method == "GET" and "/pulls" in path:
            return 200, []
        return 200, {}

    def request(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> RawResponse:
        self.calls.append((method, url, dict(headers), body))
        parsed = json.loads(body) if body else None
        status, payload = self.handler(method, url.removeprefix(API), parsed)
        return RawResponse(status, dict(self.headers), json.dumps(payload).encode())

    @property
    def paths(self) -> list[tuple[str, str]]:
        return [(m, u.removeprefix(API)) for m, u, _, _ in self.calls]


class FakeRun:
    def __init__(
        self,
        result: RunResult | None = None,
        version: str = "git version 2.39.5 (Apple Git-154)",
        remote: str = "https://github.com/hey-sotto/sotto.git",
        push_remote: str | None = None,
        version_rc: int = 0,
    ) -> None:
        self.result = result or RunResult(0, "")
        self.version = RunResult(version_rc, version)
        self.remote = RunResult(0, remote)
        self.push_remote = RunResult(0, remote if push_remote is None else push_remote)
        self.calls: list[tuple[list[str], Path | None, dict[str, str] | None, str | None]] = []

    def __call__(
        self,
        argv: Sequence[str],
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        input: str | None = None,
    ) -> RunResult:
        self.calls.append((list(argv), cwd, None if env is None else dict(env), input))
        if list(argv)[1:2] == ["--version"]:
            return self.version
        if list(argv)[1:4] == ["remote", "get-url", "--push"]:
            return self.push_remote
        if list(argv)[1:3] == ["remote", "get-url"]:
            return self.remote
        return self.result

    @property
    def pushes(self) -> list[tuple[list[str], Path | None, dict[str, str] | None, str | None]]:
        return [c for c in self.calls if c[0][1:2] == ["push"]]


def make(
    handler: Handler | None = None, run: FakeRun | None = None
) -> tuple[GitHub, RecordingTransport]:
    transport = RecordingTransport(handler)
    return GitHub(transport, Secret(TOKEN_VALUE), run=run, repo_dir=Path("/work/repo")), transport
