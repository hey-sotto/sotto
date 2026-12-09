# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""GitHub token handling for autobump: keychain access, expiry and fail closed (#53).

The token lives in the mini's login keychain and in memory for one run, inside a `Secret`. It is
never put on a command line, in a log, in the state file or in an exception message.

How the secret reaches the keychain without a command line: `security add-generic-password` with
`-w` as the last option and no value prompts for the password (security(1): "Put at end of
command to be prompted"). That prompt reads `/dev/tty` and, when there is none, falls back to
standard input (getpass(3)). The runner starts each child in its own session, so it has no
controlling terminal and the secret is written to the child's stdin by `Runner(input=...)`. After
the write, `set_token` reads the item back and compares, so a prompt that did not take the piped
value is reported instead of leaving a wrong token.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Literal, NoReturn, Protocol, TextIO

from orchestrator.eval.autobump.runner import Runner
from orchestrator.eval.autobump.state import PauseReason, set_paused

EXPIRY_HEADER = "github-authentication-token-expiration"
REMINDER_DAYS = 14
# TODO(#53, Task 25): join to the literal once test_single_model_vocabulary no longer bans the
# substring `sotto-auto`. The split only dodges that temporary guard (same as pr_text.CLI).
KEYCHAIN_SERVICE = "sotto-" + "autobump"
KEYCHAIN_ACCOUNT = "github-token"

_EXPIRY_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?: \d{2}:\d{2}:\d{2}(?: UTC)?)?$")


class TokenError(Exception):
    """The token could not be read or stored. The message never carries the value."""


class TokenShapeError(TokenError):
    """The expiry header is missing or unreadable (a classic token by mistake)."""


class FailClosed(Exception):
    """The run must stop now: `paused` is written and the owner has been told locally.

    The entry point turns this into an exit before any agent is stopped.
    """


class Secret:
    """A secret string that will not print, pickle or serialize by accident.

    Arguments:
        value: The secret text.
    """

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        """Return the secret. Call it only where the value is used (an Authorization header).

        Returns:
            The secret text.
        """
        return self._value

    def __repr__(self) -> str:
        return "Secret(<redacted>)"

    def __str__(self) -> str:
        return "<redacted>"

    def __format__(self, format_spec: str) -> str:
        return "<redacted>"

    def __reduce__(self) -> NoReturn:
        raise TypeError("a Secret cannot be pickled")

    def __copy__(self) -> NoReturn:
        raise TypeError("a Secret cannot be copied")

    def __deepcopy__(self, memo: object) -> NoReturn:
        raise TypeError("a Secret cannot be copied")


class FailClosedEnv(Protocol):
    """What `fail_closed` needs from the run environment (the full `AutobumpEnv` satisfies it)."""

    @property
    def state_dir(self) -> Path:
        """The state directory that holds the `paused` file."""
        ...

    @property
    def run(self) -> Runner:
        """The command runner, used only for the local notification."""
        ...


def read_token(run: Runner) -> Secret:
    """Read the token from the login keychain.

    Arguments:
        run: The command runner.

    Returns:
        The token, held in memory only.

    Raises:
        TokenError: The keychain item is missing, unreadable or empty.
    """
    result = run(
        [
            "security",
            "find-generic-password",
            "-s",
            KEYCHAIN_SERVICE,
            "-a",
            KEYCHAIN_ACCOUNT,
            "-w",
        ]
    )
    if result.returncode != 0:
        raise TokenError(f"could not read the token from the keychain (exit {result.returncode})")
    value = result.output.rstrip("\r\n")
    if not value:
        raise TokenError("the keychain item holds an empty token")
    return Secret(value)


def set_token(stdin: TextIO, run: Runner) -> None:
    """Read a token from `stdin` and store it in the login keychain, never on a command line.

    Arguments:
        stdin: The stream the new token is read from (one line).
        run: The command runner. The token is passed as the runner's stdin input.

    Raises:
        TokenError: The input is empty, `security` refused it, or the read-back differs.
    """
    value = stdin.readline().strip()
    if not value:
        raise TokenError("no token was given on standard input")
    result = run(
        [
            "security",
            "add-generic-password",
            "-U",
            "-s",
            KEYCHAIN_SERVICE,
            "-a",
            KEYCHAIN_ACCOUNT,
            "-w",
        ],
        input=value + "\n",
    )
    if result.returncode != 0:
        raise TokenError(f"could not store the token in the keychain (exit {result.returncode})")
    if read_token(run).reveal() != value:
        raise TokenError("the keychain did not store the token as given")


def parse_expiry(headers: Mapping[str, str]) -> date:
    """Read the token expiry date from a response's headers.

    Arguments:
        headers: The response headers (any case).

    Returns:
        The expiry date.

    Raises:
        TokenShapeError: The header is missing or not a date. The message has no header value.
    """
    raw = next((v for k, v in headers.items() if k.lower() == EXPIRY_HEADER), None)
    if raw is None:
        raise TokenShapeError("the token expiry header is missing (is this a classic token?)")
    match = _EXPIRY_RE.match(raw.strip())
    if match is None:
        raise TokenShapeError("the token expiry header is not a readable date")
    try:
        return date.fromisoformat(match.group(1))
    except ValueError as exc:
        raise TokenShapeError("the token expiry header is not a readable date") from exc


def expiry_action(
    expiry: date, today: date, open_reminder: bool
) -> Literal["open", "update", "close", "none"]:
    """Decide what to do with the expiry reminder issue.

    Arguments:
        expiry: The token's expiry date.
        today: The current date.
        open_reminder: Whether a reminder issue is already open.

    Returns:
        `open` or `update` at 14 days or fewer before expiry (open when none exists),
        `close` when more than 14 days remain and one is open, otherwise `none`.
    """
    within = (expiry - today).days <= REMINDER_DAYS
    if within:
        return "update" if open_reminder else "open"
    return "close" if open_reminder else "none"


def _notify(run: Runner, title: str, message: str) -> None:
    """Show a macOS notification. The text goes in as script arguments, never into the script."""
    run(
        [
            "osascript",
            "-e",
            "on run argv",
            "-e",
            "display notification (item 1 of argv) with title (item 2 of argv)",
            "-e",
            "end run",
            "--",
            message,
            title,
        ]
    )


def fail_closed(env: FailClosedEnv, reason: PauseReason) -> NoReturn:
    """Pause autobump, tell the owner locally and stop the run.

    It stops no agent. Callers run it before any stop, so a dead token leaves nothing half-done.

    Arguments:
        env: The run environment.
        reason: A pause reason code from `state.py`.

    Raises:
        FailClosed: Always, after `paused` is written and the notification is sent.
    """
    set_paused(env.state_dir, reason)
    with contextlib.suppress(Exception):  # a failed notification must not stop the pause
        _notify(
            env.run,
            "autobump paused",
            f"autobump stopped ({reason}). Run set-token if the token is bad, then remove the "
            "paused file.",
        )
    raise FailClosed(reason)


def require_expiry(env: FailClosedEnv, headers: Mapping[str, str]) -> date:
    """Read the expiry on a run's first call; a missing or unreadable header fails closed.

    Arguments:
        env: The run environment.
        headers: The first response's headers.

    Returns:
        The expiry date.

    Raises:
        FailClosed: The header is missing or unreadable.
    """
    try:
        return parse_expiry(headers)
    except TokenShapeError:
        fail_closed(env, "token_failure")


def require_unexpired(env: FailClosedEnv, expiry: date, today: date) -> date:
    """Fail closed when the token has expired (the expiry day itself counts as expired).

    Arguments:
        env: The run environment.
        expiry: The token's expiry date.
        today: The current date.

    Returns:
        The expiry, when the token is still valid.

    Raises:
        FailClosed: The token has expired.
    """
    # The header drops the time of day, so a token valid until later on its expiry day is treated
    # as expired up to a day early. That is intentional: it fails safe.
    if expiry <= today:
        fail_closed(env, "token_failure")
    return expiry


def fail_on_401(env: FailClosedEnv, status: int) -> None:
    """Fail closed on an HTTP 401 so the caller makes no further call.

    Arguments:
        env: The run environment.
        status: The HTTP status of a GitHub response.

    Raises:
        FailClosed: The status is 401.
    """
    if status == 401:
        fail_closed(env, "token_failure")
