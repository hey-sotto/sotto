# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the autobump GitHub client and pull request opening (#53). No network."""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from orchestrator.eval.autobump import github as gh_mod
from orchestrator.eval.autobump import pr as pr_mod
from orchestrator.eval.autobump.github import (
    AuthError,
    GitHub,
    GitHubError,
    GitVersionError,
    RemoteError,
    UrllibTransport,
)
from orchestrator.eval.autobump.guards import GuardResult, Tripped
from orchestrator.eval.autobump.pr import already_attempted, open_pr, supersede
from orchestrator.eval.autobump.pr_text import REVIEW_LABEL
from orchestrator.eval.autobump.runner import RunResult
from orchestrator.eval.autobump.state import PendingMerge, State
from orchestrator.eval.autobump.token import Secret, TokenShapeError

from .shim import (
    API,
    REPO,
    REPO_FULL,
    TOKEN_VALUE,
    FakeRun,
    RecordingTransport,
    make,
)

PASSED = GuardResult(passed=True, tripped=[], notices=[])
TRIPPED = GuardResult(
    passed=False,
    tripped=[Tripped(guard=1, model="gemma4:31b-mlx", code="overall_drop", detail={"drop": 0.1})],
    notices=[],
)


def labels_posted(t: RecordingTransport) -> list[str]:
    out: list[str] = []
    for method, url, _, body in t.calls:
        if method == "POST" and url.endswith("/labels"):
            assert body is not None
            out += json.loads(body)["labels"]
    return out


# --- opening --------------------------------------------------------------------------------


def test_pass_labels_and_records_pending_merge_and_does_not_merge() -> None:
    gh, t = make()
    state = State()
    result = open_pr(
        gh, version="0.41.7", body="body text", guards=PASSED, content_hash="abc", state=state
    )
    assert result.opened and result.number == 101
    assert labels_posted(t) == ["version:patch", "autobump:guards-passed"]
    assert list(state.pending_merge) == [101]
    assert state.pending_merge[101].content_hash == "abc"
    assert json.loads(state.pending_merge[101].guards_json)["passed"] is True
    create = next(c for c in t.calls if c[0] == "POST" and c[1].endswith("/pulls"))
    sent = json.loads(create[3] or b"")
    assert sent["base"] == "main"
    assert sent["head"] == "autobump/ollama-0.41.7"
    assert sent["body"] == "body text"
    assert sent["title"].startswith("chore(eval): pin the engine to Ollama 0.41.7")
    for _method, path in t.paths:
        assert "/merge" not in path
    for _, _, _, body in t.calls:
        assert b"merge" not in (body or b"").lower().replace(b"merge_", b"")


def test_trip_labels_comments_and_records_no_pending_merge() -> None:
    gh, t = make()
    state = State()
    result = open_pr(
        gh, version="0.41.7", body="b", guards=TRIPPED, content_hash="abc", state=state
    )
    assert result.opened
    assert labels_posted(t) == ["version:patch", REVIEW_LABEL]
    assert state.pending_merge == {}
    comments = [c for c in t.calls if c[1].endswith("/issues/101/comments")]
    assert len(comments) == 1
    assert "overall_drop" in json.loads(comments[0][3] or b"")["body"]


def test_second_run_same_version_opens_nothing() -> None:
    gh, t = make()
    state = State()
    open_pr(gh, version="0.41.7", body="b", guards=PASSED, content_hash="h", state=state)
    assert already_attempted(state, "0.41.7")
    before = len(t.calls)
    again = open_pr(gh, version="0.41.7", body="b", guards=PASSED, content_hash="h", state=state)
    assert not again.opened and again.skipped
    assert len(t.calls) == before
    assert not already_attempted(state, "0.41.8")


def test_already_attempted_reads_any_state_entry() -> None:
    assert already_attempted(State(attempted={"0.41.7": "failed"}), "0.41.7")


def test_newer_version_closes_older_pr() -> None:
    def handler(method: str, path: str, body: dict[str, Any] | None) -> tuple[int, Any]:
        if method == "GET" and "/pulls" in path:
            return 200, [
                {"number": 7, "head": {"ref": "autobump/ollama-0.41.6", "repo": REPO_FULL}},
                {"number": 8, "head": {"ref": "feat/other", "repo": REPO_FULL}},
                {"number": 9, "head": {"ref": "autobump/ollama-0.41.30", "repo": REPO_FULL}},
                {
                    "number": 10,
                    "head": {"ref": "autobump/ollama-0.41.5", "repo": {"full_name": "x/y"}},
                },
            ]
        return 200, {}

    gh, t = make(handler)
    state = State(pending_merge={7: PendingMerge("{}", "h"), 9: PendingMerge("{}", "h")})
    closed = supersede(gh, state, "0.41.7")
    assert closed == [7]
    assert ("PATCH", f"{REPO}/pulls/7") in t.paths
    patch = next(c for c in t.calls if c[0] == "PATCH")
    assert json.loads(patch[3] or b"") == {"state": "closed"}
    assert any(p == f"{REPO}/issues/7/comments" for _, p in t.paths)
    assert not any("/pulls/9" in p or "/pulls/8" in p or "/pulls/10" in p for _, p in t.paths)
    assert list(state.pending_merge) == [9]


def test_labels_go_through_issues_api() -> None:
    gh, t = make()
    open_pr(gh, version="0.41.7", body="b", guards=PASSED, content_hash="h", state=State())
    label_calls = [p for _, p in t.paths if "label" in p]
    assert label_calls and all(p == f"{REPO}/issues/101/labels" for p in label_calls)
    assert not any("/pulls/101/labels" in p for _, p in t.paths)


def test_failed_label_leaves_no_pending_merge() -> None:
    def handler(method: str, path: str, body: dict[str, Any] | None) -> tuple[int, Any]:
        if path.endswith("/pulls") and method == "POST":
            return 201, {"number": 5, "html_url": "u"}
        if path.endswith("/labels") and body and "autobump:guards-passed" in body["labels"]:
            return 500, {"message": "boom"}
        return 200, {}

    gh, _ = make(handler)
    state = State()
    with pytest.raises(GitHubError):
        open_pr(gh, version="0.41.7", body="b", guards=PASSED, content_hash="h", state=state)
    assert state.pending_merge == {}


def _flaky_labels() -> tuple[Any, RecordingTransport, dict[str, bool]]:
    gh, t = make()
    broken = {"on": True}
    default = t.default

    def handler(method: str, path: str, body: dict[str, Any] | None) -> tuple[int, Any]:
        if broken["on"] and method == "POST" and path.endswith("/labels"):
            return 500, {"message": "boom"}
        return default(method, path, body)

    t.handler = handler
    return gh, t, broken


def test_a_pr_orphaned_by_a_later_failure_is_recorded_and_resumed() -> None:
    gh, t, broken = _flaky_labels()
    state = State()
    created: list[int] = []
    with pytest.raises(GitHubError):
        open_pr(
            gh,
            version="0.41.7",
            body="b",
            guards=PASSED,
            content_hash="h",
            state=state,
            base_sha="a" * 40,
            on_created=created.append,
        )
    assert created == [101]  # reported before the label step, so the caller can save it
    assert state.extra["created_prs"] == {"0.41.7": 101}
    assert state.pending_merge == {}
    broken["on"] = False
    result = open_pr(
        gh, version="0.41.7", body="b", guards=PASSED, content_hash="h", state=state,
        base_sha="a" * 40,
    )  # fmt: skip
    assert (result.opened, result.number, result.pending_merge) == (True, 101, True)
    assert len([p for m, p in t.paths if m == "POST" and p.endswith("/pulls")]) == 1
    assert state.pending_merge[101].base_sha == "a" * 40
    assert state.attempted["0.41.7"] == "pr_guards_passed"
    assert "created_prs" not in state.extra or "0.41.7" not in state.extra["created_prs"]


def test_a_resumed_review_pr_gets_its_label_and_one_comment() -> None:
    gh, t, broken = _flaky_labels()
    state = State()
    with pytest.raises(GitHubError):
        open_pr(gh, version="0.41.7", body="b", guards=TRIPPED, content_hash="h", state=state)
    broken["on"] = False
    result = open_pr(gh, version="0.41.7", body="b", guards=TRIPPED, content_hash="h", state=state)
    assert result.number == 101 and not result.pending_merge
    assert REVIEW_LABEL in labels_posted(t)
    assert len([p for m, p in t.paths if m == "POST" and p.endswith("/comments")]) == 1
    assert state.attempted["0.41.7"] == "pr_needs_review"


def _orphan(gh: Any, broken: dict[str, bool], state: State) -> None:
    with pytest.raises(GitHubError):
        open_pr(gh, version="0.41.7", body="b", guards=PASSED, content_hash="h", state=state)
    broken["on"] = False


def test_a_resumed_pr_returns_its_real_url() -> None:
    gh, _t, broken = _flaky_labels()
    state = State()
    _orphan(gh, broken, state)
    result = open_pr(gh, version="0.41.7", body="b", guards=PASSED, content_hash="h", state=state)
    assert result.number == 101
    assert result.url == "https://example.invalid/101"


@pytest.mark.parametrize("closed", ["state", "gone"])
def test_a_recorded_pr_that_is_no_longer_open_is_replaced(closed: str) -> None:
    gh, t, broken = _flaky_labels()
    state = State()
    _orphan(gh, broken, state)
    default = t.handler

    def handler(method: str, path: str, body: dict[str, Any] | None) -> tuple[int, Any]:
        if method == "GET" and path.endswith("/pulls/101"):
            if closed == "gone":
                return 404, {"message": "Not Found"}
            return 200, {"number": 101, "state": "closed", "html_url": "u"}
        return default(method, path, body)

    t.handler = handler
    result = open_pr(gh, version="0.41.7", body="b", guards=PASSED, content_hash="h", state=state)
    assert result.number == 102  # a fresh pull request, not the dead one
    assert list(state.pending_merge) == [102]
    assert "created_prs" not in state.extra


def test_a_failing_lookup_of_the_recorded_pr_is_not_treated_as_closed() -> None:
    gh, t, broken = _flaky_labels()
    state = State()
    _orphan(gh, broken, state)
    default = t.handler
    t.handler = lambda m, p, b: (
        (500, {"message": "x"}) if m == "GET" and p.endswith("/pulls/101") else default(m, p, b)
    )
    with pytest.raises(GitHubError):
        open_pr(gh, version="0.41.7", body="b", guards=PASSED, content_hash="h", state=state)
    assert state.extra["created_prs"] == {"0.41.7": 101}


def test_supersede_drops_the_orphans_of_older_versions_only() -> None:
    gh, _t = make()
    state = State()
    state.extra["created_prs"] = {"0.41.5": 90, "0.41.7": 91, "0.41.9": 92}
    supersede(gh, state, "0.41.8")
    assert state.extra["created_prs"] == {"0.41.9": 92}
    state.extra["created_prs"] = {"0.41.5": 90}
    supersede(gh, state, "0.41.8")
    assert "created_prs" not in state.extra


def test_bad_version_refused_before_any_call() -> None:
    gh, t = make()
    with pytest.raises(ValueError):
        open_pr(gh, version="0.40", body="b", guards=PASSED, content_hash="h", state=State())
    assert t.calls == []


# --- no merge anywhere ----------------------------------------------------------------------


def test_client_exposes_no_merge_call() -> None:
    gh, _ = make()
    assert not [n for n in dir(gh) if "merge" in n.lower()]
    assert not [n for n in dir(pr_mod) if "merge" in n.lower() and n != "PendingMerge"]
    assert not [n for n in dir(gh_mod) if "merge" in n.lower()]


# --- token handling -------------------------------------------------------------------------


def test_token_only_in_authorization_header_and_never_elsewhere(tmp_path: Path) -> None:
    gh, t = make()
    state = State()
    open_pr(gh, version="0.41.7", body="b", guards=TRIPPED, content_hash="h", state=state)
    supersede(gh, state, "0.41.8")
    for _method, url, headers, body in t.calls:
        assert TOKEN_VALUE not in url
        assert TOKEN_VALUE not in (body or b"").decode()
        auth = [k for k, v in headers.items() if TOKEN_VALUE in v]
        assert auth == ["Authorization"]
        assert headers["Authorization"] == f"Bearer {TOKEN_VALUE}"
    assert TOKEN_VALUE not in json.dumps(
        {str(k): v.guards_json for k, v in state.pending_merge.items()}
    )
    assert TOKEN_VALUE not in repr(gh) and TOKEN_VALUE not in str(vars(gh).get("_token"))


def test_error_messages_never_carry_the_token() -> None:
    def handler(method: str, path: str, body: dict[str, Any] | None) -> tuple[int, Any]:
        return 422, {"message": f"echo {TOKEN_VALUE}"}

    gh, _ = make(handler)
    with pytest.raises(GitHubError) as exc:
        gh.post(f"{REPO}/pulls", {"title": "x"})
    assert TOKEN_VALUE not in str(exc.value) and TOKEN_VALUE not in repr(exc.value)


@pytest.mark.parametrize(
    "path",
    [
        "/repos/other/repo/pulls",
        "/user",
        "repos/hey-sotto/sotto/pulls",
        "https://evil.example/repos/hey-sotto/sotto/pulls",
        "//evil.example/repos/hey-sotto/sotto/pulls",
        f"{REPO}/../../../user",
        f"{REPO}/%2e%2e/x",
        f"{REPO}/pulls@evil.example",
        f"{REPO}/pulls#x",
        f"{REPO}/pulls\\x",
        f"{REPO}/pulls x",
        f"{REPO}/pulls\n",
        "/repos/hey-sotto/sotto",
        "/repos/hey-sotto/sotto-evil/pulls",
    ],
)
def test_bad_paths_refused_before_any_send(path: str) -> None:
    gh, t = make()
    with pytest.raises(ValueError):
        gh.get(path)
    assert t.calls == []


def test_401_raises_auth_error_and_stops_further_calls() -> None:
    gh, t = make(lambda m, p, b: (401, {"message": "Bad credentials"}))
    with pytest.raises(AuthError) as exc:
        gh.get(f"{REPO}/pulls")
    assert TOKEN_VALUE not in str(exc.value)
    with pytest.raises(AuthError):
        gh.get(f"{REPO}/pulls")
    assert len(t.calls) == 1


def test_first_call_records_expiry() -> None:
    gh, _ = make()
    assert gh.expiry is None
    gh.get(f"{REPO}/pulls")
    assert gh.expiry == date(2027, 3, 1)


def test_missing_expiry_header_on_first_call_raises_shape_error() -> None:
    t = RecordingTransport(headers={})
    gh = GitHub(t, Secret(TOKEN_VALUE))
    with pytest.raises(TokenShapeError):
        gh.get(f"{REPO}/pulls")


# --- push_branch ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "branch",
    [
        "main",
        "feat/x",
        "autobump/ollama-0.40",
        "autobump/ollama-0.41.7-rc1",
        "autobump/ollama-0.41.7\n",
        "autobump/ollama-0.41.7 --force",
        "refs/heads/autobump/ollama-0.41.7",
        "+autobump/ollama-0.41.7",
        "autobump/ollama-0.41.7:main",
        "xautobump/ollama-0.41.7",
        "",
    ],
)
def test_push_refused_outside_autobump_prefix(branch: str) -> None:
    run = FakeRun()
    gh, _ = make(run=run)
    with pytest.raises(ValueError):
        gh.push_branch(branch)
    assert run.calls == []


def test_push_keeps_token_off_argv_and_in_child_env_only() -> None:
    run = FakeRun(RunResult(0, f"to origin {TOKEN_VALUE}"))
    gh, _ = make(run=run)
    outcome = gh.push_branch("autobump/ollama-0.41.7")
    argv, cwd, env, stdin = run.pushes[0]
    assert argv == [
        "git",
        "push",
        "origin",
        "refs/heads/autobump/ollama-0.41.7:refs/heads/autobump/ollama-0.41.7",
    ]
    assert cwd == Path("/work/repo")
    assert stdin is None
    assert env is not None
    assert not any(TOKEN_VALUE in a for a in argv)
    encoded = base64.b64encode(f"x-access-token:{TOKEN_VALUE}".encode()).decode()
    assert env["GIT_CONFIG_COUNT"] == "1"
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
    assert env["GIT_CONFIG_VALUE_0"] == f"AUTHORIZATION: basic {encoded}"
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert "GIT_ASKPASS" not in env
    assert outcome.ok
    assert TOKEN_VALUE not in outcome.output and encoded not in outcome.output
    assert "--force" not in argv and not any(a.startswith("+") for a in argv)


def test_push_failure_reports_without_token() -> None:
    run = FakeRun(RunResult(1, "denied"))
    gh, _ = make(run=run)
    outcome = gh.push_branch("autobump/ollama-0.41.7")
    assert not outcome.ok and outcome.returncode == 1


def test_push_refused_for_a_non_github_https_remote() -> None:
    for remote in (
        "git@github.com:hey-sotto/sotto.git",
        "https://evil.example/hey-sotto/sotto.git",
        "https://github.com.evil.example/hey-sotto/sotto.git",
        "http://github.com/hey-sotto/sotto.git",
        "https://github.com/other/repo.git",
        "",
    ):
        run = FakeRun(remote=remote)
        gh, _ = make(run=run)
        with pytest.raises(RemoteError):
            gh.push_branch("autobump/ollama-0.41.7")
        assert run.pushes == []
        assert all(TOKEN_VALUE not in " ".join(c[0]) for c in run.calls)


def test_push_checks_both_fetch_and_push_urls() -> None:
    run = FakeRun()
    gh, _ = make(run=run)
    assert gh.push_branch("autobump/ollama-0.41.7").ok
    argvs = [c[0] for c in run.calls]
    assert ["git", "remote", "get-url", "origin"] in argvs
    assert ["git", "remote", "get-url", "--push", "origin"] in argvs


def test_push_refused_when_only_the_push_url_differs() -> None:
    for other in ("git@github.com:hey-sotto/sotto.git", "https://evil.example/x/y.git", ""):
        run = FakeRun(push_remote=other)
        gh, _ = make(run=run)
        with pytest.raises(RemoteError):
            gh.push_branch("autobump/ollama-0.41.7")
        assert run.pushes == []


def test_push_refused_when_git_version_command_fails() -> None:
    run = FakeRun(version="git version 2.39.5", version_rc=1)
    gh, _ = make(run=run)
    with pytest.raises(GitVersionError):
        gh.push_branch("autobump/ollama-0.41.7")
    assert run.pushes == []


def test_push_accepts_the_https_remote_without_dot_git() -> None:
    run = FakeRun(remote="https://github.com/hey-sotto/sotto\n")
    gh, _ = make(run=run)
    assert gh.push_branch("autobump/ollama-0.41.7").ok


@pytest.mark.parametrize(
    "version", ["git version 2.30.9", "git version 1.9.0", "garbage", "", "git version 2"]
)
def test_push_refused_for_old_or_unreadable_git(version: str) -> None:
    run = FakeRun(version=version)
    gh, _ = make(run=run)
    with pytest.raises(GitVersionError):
        gh.push_branch("autobump/ollama-0.41.7")
    assert run.pushes == []


@pytest.mark.parametrize(
    "version", ["git version 2.31.0", "git version 2.50.1", "git version 3.0.0"]
)
def test_push_allowed_for_git_231_or_newer(version: str) -> None:
    gh, _ = make(run=FakeRun(version=version))
    assert gh.push_branch("autobump/ollama-0.41.7").ok


def test_push_without_runner_is_an_error() -> None:
    gh, _ = make()
    with pytest.raises(RuntimeError):
        gh.push_branch("autobump/ollama-0.41.7")


# --- production transport (injected opener only) ---------------------------------------------


class FakeHttpResponse:
    def __init__(self, status: int, body: bytes, headers: dict[str, str]) -> None:
        self.status = status
        self._body = body
        self.headers = headers

    def read(self, amount: int = -1) -> bytes:
        return self._body if amount < 0 else self._body[:amount]

    def __enter__(self) -> FakeHttpResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class FakeOpener:
    def __init__(self, response: Any = None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.requests: list[tuple[urllib.request.Request, float | None]] = []

    def open(self, req: urllib.request.Request, timeout: float | None = None) -> Any:
        self.requests.append((req, timeout))
        if self.error:
            raise self.error
        return self.response


def test_urllib_transport_sends_https_to_api_host_with_timeout() -> None:
    opener = FakeOpener(FakeHttpResponse(200, b"{}", {"X-A": "b"}))
    tr = UrllibTransport(opener=opener, timeout=7)
    raw = tr.request("GET", f"{API}{REPO}/pulls", {"Authorization": "Bearer t"}, None)
    req, timeout = opener.requests[0]
    assert req.full_url == f"{API}{REPO}/pulls" and timeout == 7
    assert req.get_method() == "GET"
    assert raw.status == 200 and raw.body == b"{}" and raw.headers["X-A"] == "b"


@pytest.mark.parametrize(
    "url",
    [
        "http://api.github.com/repos/hey-sotto/sotto/pulls",
        "https://evil.example/repos/hey-sotto/sotto/pulls",
        "https://api.github.com.evil.example/x",
        "https://api.github.com@evil.example/x",
        "file:///etc/passwd",
    ],
)
def test_urllib_transport_refuses_other_hosts_and_schemes(url: str) -> None:
    opener = FakeOpener(FakeHttpResponse(200, b"{}", {}))
    with pytest.raises(ValueError):
        UrllibTransport(opener=opener).request("GET", url, {}, None)
    assert opener.requests == []


def test_urllib_transport_returns_http_errors_as_responses() -> None:
    err = urllib.error.HTTPError(
        f"{API}/x",
        404,
        "nf",
        {"X-B": "c"},
        None,  # type: ignore[arg-type]
    )
    opener = FakeOpener(error=err)
    raw = UrllibTransport(opener=opener).request("GET", f"{API}{REPO}/pulls", {}, None)
    assert raw.status == 404


def test_urllib_transport_error_message_has_no_url_or_token() -> None:
    opener = FakeOpener(error=urllib.error.URLError(f"boom {TOKEN_VALUE}"))
    with pytest.raises(GitHubError) as exc:
        UrllibTransport(opener=opener).request("GET", f"{API}{REPO}/pulls", {}, None)
    assert TOKEN_VALUE not in str(exc.value)


def test_default_opener_has_no_proxy_and_follows_no_redirect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("https_proxy", "http://proxy.invalid:3128")
    opener = gh_mod.build_default_opener()
    names = [type(h).__name__ for h in opener.handlers]
    assert not [h for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler)]
    assert "NoRedirect" in names and "HTTPRedirectHandler" not in names
    redirect = next(h for h in opener.handlers if type(h).__name__ == "NoRedirect")
    req = urllib.request.Request(f"{API}/x")
    assert (
        redirect.redirect_request(req, None, 302, "Found", {}, "https://evil.example/")  # type: ignore[arg-type]
        is None
    )


def test_urllib_transport_caps_the_response_size() -> None:
    opener = FakeOpener(FakeHttpResponse(200, b"x" * 11, {}))
    with pytest.raises(GitHubError):
        UrllibTransport(opener=opener, max_bytes=10).request("GET", f"{API}{REPO}/pulls", {}, None)
    ok = FakeOpener(FakeHttpResponse(200, b"x" * 10, {}))
    raw = UrllibTransport(opener=ok, max_bytes=10).request("GET", f"{API}{REPO}/pulls", {}, None)
    assert len(raw.body) == 10
    assert UrllibTransport(opener=ok).max_bytes == 8 * 1024 * 1024


def test_urllib_transport_caps_an_error_body_too() -> None:
    import io

    err = urllib.error.HTTPError(f"{API}/x", 500, "e", {}, io.BytesIO(b"y" * 11))  # type: ignore[arg-type]
    with pytest.raises(GitHubError):
        UrllibTransport(opener=FakeOpener(error=err), max_bytes=10).request(
            "GET", f"{API}{REPO}/pulls", {}, None
        )


# --- expiry is established before any write --------------------------------------------------


def test_a_write_first_still_checks_expiry_before_sending_it() -> None:
    t = RecordingTransport(headers={})
    gh = GitHub(t, Secret(TOKEN_VALUE))
    with pytest.raises(TokenShapeError):
        gh.post(f"{REPO}/pulls", {"title": "x"})
    assert all(m == "GET" for m, _ in t.paths) and t.calls


def test_a_write_first_records_expiry_automatically() -> None:
    gh, t = make()
    gh.post(f"{REPO}/issues/1/comments", {"body": "x"})
    assert gh.expiry == date(2027, 3, 1)
    assert [m for m, _ in t.paths] == ["GET", "POST"]
    gh.post(f"{REPO}/issues/1/comments", {"body": "x"})
    assert [m for m, _ in t.paths] == ["GET", "POST", "POST"]


def test_pass_records_the_fork_point_in_the_pending_entry() -> None:
    gh, _ = make()
    state = State()
    open_pr(
        gh,
        version="0.41.7",
        body="b",
        guards=PASSED,
        content_hash="abc",
        state=state,
        base_sha="c" * 40,
    )
    assert state.pending_merge[101].base_sha == "c" * 40
    other = State()
    open_pr(gh, version="0.41.8", body="b", guards=PASSED, content_hash="abc", state=other)
    assert other.pending_merge[102].base_sha is None
