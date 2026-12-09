# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for autobump token handling (#53). Fakes only: no real keychain, no network."""

from __future__ import annotations

import io
import json
import logging
import pickle
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pytest

from orchestrator.eval.autobump.runner import RunResult, SubprocessRunner
from orchestrator.eval.autobump.state import StateStore, paused
from orchestrator.eval.autobump.token import (
    EXPIRY_HEADER,
    FailClosed,
    Secret,
    TokenError,
    TokenShapeError,
    expiry_action,
    fail_closed,
    fail_on_401,
    parse_expiry,
    read_token,
    require_expiry,
    require_unexpired,
    set_token,
)

SECRET = "github_pat_UNIQUE_SECRET_VALUE_123"


class FakeSecurity:
    """A fake runner that plays `security` and `osascript`, recording every argv and input."""

    def __init__(self, stored: str | None = None, fail_add: bool = False) -> None:
        self.stored = stored
        self.fail_add = fail_add
        self.calls: list[list[str]] = []
        self.inputs: list[str | None] = []

    def __call__(
        self,
        argv: Sequence[str],
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        input: str | None = None,
    ) -> RunResult:
        self.calls.append(list(argv))
        self.inputs.append(input)
        if argv[0] == "osascript":
            return RunResult(0, "")
        assert argv[0] == "security"
        if argv[1] == "find-generic-password":
            if self.stored is None:
                return RunResult(44, "The specified item could not be found in the keychain.")
            return RunResult(0, self.stored + "\n")
        if argv[1] == "add-generic-password":
            if self.fail_add:
                return RunResult(1, "denied")
            assert argv[-1] == "-w"
            assert input is not None
            self.stored = input.rstrip("\n")
            return RunResult(0, "")
        raise AssertionError(argv)


@dataclass
class Env:
    state_dir: Path
    run: FakeSecurity = field(default_factory=FakeSecurity)


def test_secret_repr_is_redacted() -> None:
    secret = Secret(SECRET)
    for text in (repr(secret), str(secret), f"{secret}", f"{secret!r}", format(secret, ">40")):
        assert SECRET not in text
    assert secret.reveal() == SECRET
    with pytest.raises(TypeError):
        pickle.dumps(secret)
    with pytest.raises(TypeError):
        json.dumps({"t": secret})


def test_read_token_strips_newline_and_builds_argv() -> None:
    run = FakeSecurity(stored=SECRET)
    token = read_token(run)
    assert token.reveal() == SECRET
    assert run.calls[0][:2] == ["security", "find-generic-password"]
    assert run.calls[0][-1] == "-w"
    assert "-s" in run.calls[0]
    assert "-a" in run.calls[0]


def test_read_token_failure_message_has_no_value() -> None:
    run = FakeSecurity(stored=None)
    with pytest.raises(TokenError) as err:
        read_token(run)
    assert SECRET not in str(err.value)


def test_read_token_empty_is_an_error() -> None:
    run = FakeSecurity(stored="")
    with pytest.raises(TokenError):
        read_token(run)


def test_token_never_in_argv_log_or_state(
    tmp_state_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    run = FakeSecurity()
    env = Env(tmp_state_dir, run)
    set_token(io.StringIO(SECRET + "\n"), run)
    token = read_token(run)
    assert token.reveal() == SECRET
    StateStore(tmp_state_dir).save(StateStore(tmp_state_dir).load())
    with pytest.raises(FailClosed):
        fail_closed(env, "token_failure")
    for argv in run.calls:
        assert all(SECRET not in part for part in argv)
    assert SECRET not in caplog.text
    for path in tmp_state_dir.iterdir():
        assert SECRET not in path.read_text()
    # The secret travelled by stdin only.
    assert SECRET + "\n" in [i for i in run.inputs if i]


def test_set_token_failure_and_empty_input() -> None:
    with pytest.raises(TokenError) as err:
        set_token(io.StringIO(SECRET + "\n"), FakeSecurity(fail_add=True))
    assert SECRET not in str(err.value)
    with pytest.raises(TokenError):
        set_token(io.StringIO("\n"), FakeSecurity())


def test_set_token_detects_a_mismatched_readback() -> None:
    class Wrong(FakeSecurity):
        def __call__(self, argv, cwd=None, env=None, input=None):  # type: ignore[no-untyped-def]
            result = (
                super()(argv, cwd, env, input) if False else super().__call__(argv, cwd, env, input)
            )
            if argv[1:2] == ["find-generic-password"]:
                return RunResult(0, "something-else\n")
            return result

    with pytest.raises(TokenError) as err:
        set_token(io.StringIO(SECRET), Wrong())
    assert SECRET not in str(err.value)


def test_subprocess_runner_passes_input_on_stdin_only() -> None:
    code = "import sys; print(sys.stdin.read().upper())"
    runner = SubprocessRunner(timeout=30)
    argv = [sys.executable, "-I", "-c", code]
    result = runner(argv, env={"PATH": "/usr/bin:/bin"}, input="abc")
    assert result.returncode == 0
    assert "ABC" in result.output


def test_parse_expiry() -> None:
    headers = {"GitHub-Authentication-Token-Expiration": "2026-12-31 08:00:00 UTC"}
    assert parse_expiry(headers) == date(2026, 12, 31)
    assert EXPIRY_HEADER == "github-authentication-token-expiration"


@pytest.mark.parametrize("value", ["", "soon", "2026-13-40 00:00:00 UTC", "31/12/2026"])
def test_parse_expiry_unreadable(value: str) -> None:
    with pytest.raises(TokenShapeError) as err:
        parse_expiry({EXPIRY_HEADER: value})
    assert value not in str(err.value) or value == ""


def test_missing_expiry_header_fails_run_at_start(tmp_state_dir: Path) -> None:
    env = Env(tmp_state_dir)
    with pytest.raises(TokenShapeError):
        parse_expiry({"x-other": "1"})
    with pytest.raises(FailClosed):
        require_expiry(env, {"x-other": "1"})
    assert paused(tmp_state_dir)
    assert (tmp_state_dir / "paused").read_text().strip() == "token_failure"
    assert env.run.calls and env.run.calls[0][0] == "osascript"


def test_expired_token_fails_closed_before_any_stop(tmp_state_dir: Path) -> None:
    env = Env(tmp_state_dir)
    today = date(2027, 1, 1)
    assert require_unexpired(env, date(2027, 1, 2), today) == date(2027, 1, 2)
    with pytest.raises(FailClosed):  # the expiry day itself counts as expired
        require_unexpired(env, today, today)
    assert paused(tmp_state_dir)
    (tmp_state_dir / "paused").unlink()
    env.run.calls.clear()
    with pytest.raises(FailClosed):
        require_unexpired(env, date(2026, 12, 31), today)
    assert paused(tmp_state_dir)
    # Only the local notification ran: nothing stops an agent from here.
    assert [c[0] for c in env.run.calls] == ["osascript"]


def test_401_fails_closed_no_further_call(tmp_state_dir: Path) -> None:
    env = Env(tmp_state_dir)
    fail_on_401(env, 200)
    fail_on_401(env, 404)
    assert not paused(tmp_state_dir)
    with pytest.raises(FailClosed):
        fail_on_401(env, 401)
    assert paused(tmp_state_dir)
    assert [c[0] for c in env.run.calls] == ["osascript"]


def test_notification_passes_text_as_arguments_not_script(tmp_state_dir: Path) -> None:
    env = Env(tmp_state_dir)
    with pytest.raises(FailClosed):
        fail_closed(env, "token_failure")
    argv = env.run.calls[0]
    assert argv[0] == "osascript"
    assert not any("token_failure" in a for a in argv[: argv.index("--")])
    message, title = argv[argv.index("--") + 1 :]
    assert message.startswith(title.split()[0])  # same casing of the feature name


def test_reminder_opens_at_14_days_updates_then_closes_above_14() -> None:
    today = date(2026, 12, 1)
    d14, d15 = date(2026, 12, 15), date(2026, 12, 16)
    assert expiry_action(d14, today, False) == "open"
    assert expiry_action(d14, today, True) == "update"
    assert expiry_action(d15, today, True) == "close"
    assert expiry_action(d15, today, False) == "none"
    assert expiry_action(date(2026, 12, 2), today, False) == "open"
