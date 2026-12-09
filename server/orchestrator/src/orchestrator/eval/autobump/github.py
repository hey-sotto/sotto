# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""A small GitHub REST client for autobump (#53).

The token goes into exactly one place: the `Authorization` header, built at the transport
boundary in `GitHub._send`. It is never put in a URL, a request body, a log line, an exception
message or the state file. The client accepts only paths under `/repos/hey-sotto/sotto/`, so a
crafted path cannot send the token to another repository or host. There is no merge method on
this client; merging belongs to the merge gate (Task 21).

Pushing a branch hands the token to `git` through `GIT_CONFIG_COUNT` and its `KEY_n` and
`VALUE_n` variables on the child's environment, which sets `http.<url>.extraheader` for that one
process. That keeps the token off the command line (a `git -c http.extraheader=...` would show it
in the process list for every user of the machine) and off disk (nothing is written to a git
config file or a credential helper). The child's environment is readable only by the same user.
`push_branch` checks for git 2.31 or newer and for an https github.com `origin` before it pushes.
"""

from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Protocol

from orchestrator.eval.autobump.runner import Runner, minimal_environment
from orchestrator.eval.autobump.token import Secret, parse_expiry

API_HOST = "api.github.com"
API_BASE = f"https://{API_HOST}"
REPO_SLUG = "hey-sotto/sotto"
REPO_PREFIX = f"/repos/{REPO_SLUG}/"
BRANCH_RE = re.compile(r"^autobump/ollama-\d+\.\d+\.\d+$")
_PATH_RE = re.compile(r"^/repos/hey-sotto/sotto/[A-Za-z0-9._/\-]+(\?[A-Za-z0-9._=&,\-]*)?$")
_GIT_HEADER_KEY = "http.https://github.com/.extraheader"
DEFAULT_TIMEOUT = 30.0
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MIN_GIT = (2, 31)
_GIT_VERSION_RE = re.compile(r"^git version (\d+)\.(\d+)")
_REMOTE_RE = re.compile(r"^https://github\.com/hey-sotto/sotto(\.git)?$")
_PROBE_PATH = f"{REPO_PREFIX}pulls?state=open&per_page=1"
PROBE_PATH = _PROBE_PATH  # the first call of a run: cheap, and it carries the expiry header
REMOTE_RE = _REMOTE_RE


class GitHubError(Exception):
    """A GitHub call failed. The message never carries the token, a URL or a response body.

    Arguments:
        message: The safe message.
        status: The HTTP status of the response, or None when no response was read.
    """

    def __init__(self, message: str = "", status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class RemoteError(GitHubError):
    """`origin` is not the https github.com remote of this repository, so nothing was pushed."""


class GitVersionError(GitHubError):
    """The installed git is older than 2.31 or its version could not be read."""


class AuthError(GitHubError):
    """GitHub answered 401. The caller fails closed; the client sends nothing more."""


@dataclass(frozen=True)
class RawResponse:
    """What a transport returns.

    Arguments:
        status: The HTTP status.
        headers: The response headers.
        body: The raw response body.
    """

    status: int
    headers: Mapping[str, str]
    body: bytes


@dataclass(frozen=True)
class Response:
    """A parsed GitHub response.

    Arguments:
        status: The HTTP status.
        headers: The response headers.
        body: The decoded JSON body, or None when it was empty.
    """

    status: int
    headers: Mapping[str, str]
    body: Any


@dataclass(frozen=True)
class PushOutcome:
    """The result of `push_branch`. `output` has the token and its encoded form removed."""

    ok: bool
    returncode: int
    output: str = field(default="", repr=False)


class Transport(Protocol):
    """Sends one HTTP request. Tests inject a recorded-response shim."""

    def request(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> RawResponse:
        """Send a request.

        Arguments:
            method: The HTTP method.
            url: The full URL.
            headers: The request headers (carries the token as `Authorization`).
            body: The request body, or None.

        Returns:
            The response.
        """
        ...


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect, so a request never leaves the host it was sent to."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


def build_default_opener() -> urllib.request.OpenerDirector:
    """Build the opener `UrllibTransport` uses: no proxy and no redirects.

    Returns:
        An opener with an empty `ProxyHandler` (environment proxies are ignored) and a handler
        that follows no redirect.
    """
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


class UrllibTransport:
    """The production transport: https to `api.github.com` only, with a timeout.

    Arguments:
        opener: An object with `open(request, timeout=...)`. Tests inject a fake; the default
            is `build_default_opener()`.
        timeout: Seconds before a request is abandoned.
        max_bytes: The largest response body accepted; a longer one raises `GitHubError`.
    """

    def __init__(
        self,
        opener: Any = None,
        timeout: float = DEFAULT_TIMEOUT,
        max_bytes: int = MAX_RESPONSE_BYTES,
    ) -> None:
        self._opener = opener if opener is not None else build_default_opener()
        self._timeout = timeout
        self.max_bytes = max_bytes

    def _read(self, source: Any) -> bytes:
        """Read at most `max_bytes`; a longer body is an error, never a partial answer."""
        data = source.read(self.max_bytes + 1)
        if len(data) > self.max_bytes:
            raise GitHubError("GitHub response is larger than the allowed size")
        return data

    def request(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> RawResponse:
        """Send one request; see `Transport.request`.

        Arguments:
            method: The HTTP method.
            url: The full URL, which must be `https://api.github.com/...`.
            headers: The request headers.
            body: The request body, or None.

        Returns:
            The response. An HTTP error status is returned, not raised.

        Raises:
            ValueError: The URL is not https on `api.github.com` (checked before any send).
            GitHubError: The connection failed. The message has no URL or detail.
        """
        if not url.startswith(f"{API_BASE}/") or "@" in url.split("?")[0]:
            raise ValueError("refusing a URL outside https://api.github.com/")
        req = urllib.request.Request(url, data=body, headers=dict(headers), method=method)
        try:
            with self._opener.open(req, timeout=self._timeout) as resp:
                return RawResponse(int(resp.status), dict(resp.headers.items()), self._read(resp))
        except urllib.error.HTTPError as err:
            try:
                data = self._read(err) if err.fp is not None else b""
            finally:
                err.close()
            return RawResponse(err.code, dict(err.headers.items()), data)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise GitHubError(f"GitHub request failed ({type(exc).__name__})") from None


def _check_path(path: str) -> None:
    """Refuse any path that is not inside the one repository."""
    if (
        not isinstance(path, str)
        or not path.startswith(REPO_PREFIX)
        or ".." in path
        or "//" in path
        or not _PATH_RE.fullmatch(path)
    ):
        raise ValueError("the GitHub path must stay inside /repos/hey-sotto/sotto/")


class GitHub:
    """A GitHub client bound to one token and one repository.

    Arguments:
        transport: Sends the requests.
        token: The token. Revealed only when the `Authorization` header is built.
        run: The command runner, used only by `push_branch`.
        repo_dir: The working directory `git push` runs in.
    """

    def __init__(
        self,
        transport: Transport,
        token: Secret,
        *,
        run: Runner | None = None,
        repo_dir: Path | None = None,
    ) -> None:
        self._transport = transport
        self._token = token
        self._run = run
        self._repo_dir = repo_dir
        self._dead = False
        self._expiry: date | None = None

    def __repr__(self) -> str:
        return "GitHub(<redacted>)"

    @property
    def expiry(self) -> date | None:
        """The token expiry, recorded from the first response of this client.

        The guarantee: the first call of any verb reads the `github-authentication-token-expiration`
        header, and a write (`post`, `patch`, `put`) made before any response was seen first sends
        one read, so a missing or unreadable header raises `TokenShapeError` before anything is
        written. A caller cannot forget the step. A 5xx first response records nothing and the
        next call tries again. None until a response was read.
        """
        return self._expiry

    def get(self, path: str, json: Any = None) -> Response:
        """GET a repository path.

        Arguments:
            path: A path under `/repos/hey-sotto/sotto/` (a query string is allowed).
            json: Unused for GET; kept so all four verbs share one shape.

        Returns:
            The response.
        """
        return self._send("GET", path, json)

    def post(self, path: str, json: Any = None) -> Response:
        """POST JSON to a repository path.

        Arguments:
            path: A path under `/repos/hey-sotto/sotto/`.
            json: The JSON body.

        Returns:
            The response.
        """
        return self._send("POST", path, json)

    def patch(self, path: str, json: Any = None) -> Response:
        """PATCH a repository path with JSON.

        Arguments:
            path: A path under `/repos/hey-sotto/sotto/`.
            json: The JSON body.

        Returns:
            The response.
        """
        return self._send("PATCH", path, json)

    def put(self, path: str, json: Any = None) -> Response:
        """PUT JSON to a repository path.

        Arguments:
            path: A path under `/repos/hey-sotto/sotto/`.
            json: The JSON body.

        Returns:
            The response.
        """
        return self._send("PUT", path, json)

    def _send(self, method: str, path: str, payload: Any) -> Response:
        """Validate, send with the token in the header, and parse the answer."""
        if self._dead:
            raise AuthError("GitHub rejected the token earlier in this run")
        _check_path(path)
        if self.expiry is None and method != "GET":
            # A write never goes first: a read establishes the expiry (or fails closed on a
            # missing header) before any pull request, label or comment is sent.
            self._send("GET", _PROBE_PATH, None)
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "autobump",
            "Authorization": f"Bearer {self._token.reveal()}",
        }
        body = None
        if payload is not None:
            body = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        raw = self._transport.request(method, f"{API_BASE}{path}", headers, body)
        if raw.status == 401:
            self._dead = True
            raise AuthError("GitHub answered 401 (the token is rejected or expired)")
        if self.expiry is None and raw.status < 500:
            self._expiry = parse_expiry(raw.headers)  # TokenShapeError: the caller fails closed
        try:
            parsed = json.loads(raw.body) if raw.body else None
        except ValueError:
            raise GitHubError(
                f"GitHub {method} returned a body that is not JSON", raw.status
            ) from None
        response = Response(raw.status, dict(raw.headers), parsed)
        if raw.status >= 400:
            raise GitHubError(
                f"GitHub {method} {path.split('?')[0]} returned {raw.status}", raw.status
            )
        return response

    def _preflight(self, run: Runner) -> None:
        """Check git is 2.31 or newer and `origin` is this repository over https."""
        env = minimal_environment()
        version = run(["git", "--version"], cwd=self._repo_dir, env=env)
        found = _GIT_VERSION_RE.match(version.output) if version.returncode == 0 else None
        if found is None or (int(found.group(1)), int(found.group(2))) < MIN_GIT:
            raise GitVersionError("git 2.31 or newer is required to push")
        # `git push origin` uses remote.origin.pushurl when set, so check both URLs.
        for argv in (
            ["git", "remote", "get-url", "origin"],
            ["git", "remote", "get-url", "--push", "origin"],
        ):
            remote = run(argv, cwd=self._repo_dir, env=env)
            if remote.returncode != 0 or not _REMOTE_RE.fullmatch(remote.output.strip()):
                raise RemoteError("origin is not the https github.com remote of hey-sotto/sotto")

    def push_branch(self, branch: str) -> PushOutcome:
        """Push one autobump branch to origin. Nothing else can be pushed.

        The token travels as `GIT_CONFIG_*` variables on the child's environment (see the module
        docstring), never on argv. The push is never forced.

        Arguments:
            branch: The branch, which must match `autobump/ollama-X.Y.Z`.

        Returns:
            The outcome, with the token removed from the output.

        Raises:
            ValueError: The name does not match (checked before anything runs).
            RuntimeError: The client was built without a command runner.
            GitVersionError: git is older than 2.31 or its version is unreadable.
            RemoteError: `origin` (fetch or push URL) is not `https://github.com/hey-sotto/sotto(.git)`.
        """
        if not isinstance(branch, str) or not BRANCH_RE.fullmatch(branch):
            raise ValueError("refusing to push a branch outside autobump/ollama-X.Y.Z")
        if self._run is None:
            raise RuntimeError("this GitHub client has no command runner")
        self._preflight(self._run)
        secret = self._token.reveal()
        encoded = base64.b64encode(f"x-access-token:{secret}".encode()).decode()
        env = minimal_environment()
        env.update(
            {
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": _GIT_HEADER_KEY,
                "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {encoded}",
                "GIT_TERMINAL_PROMPT": "0",
            }
        )
        result = self._run(
            ["git", "push", "origin", f"refs/heads/{branch}:refs/heads/{branch}"],
            cwd=self._repo_dir,
            env=env,
        )
        output = result.output.replace(secret, "<redacted>").replace(encoded, "<redacted>")
        return PushOutcome(result.returncode == 0, result.returncode, output)
