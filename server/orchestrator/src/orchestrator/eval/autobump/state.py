# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The autobump state file and the `paused` kill switch (#53).

State lives in one directory that the caller passes in. The module never resolves the real
home on its own; `default_state_dir` is the documented default for the CLI only. Every write is
atomic (temp file in the same directory, then `os.replace`). The file holds no token or secret.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Literal, get_args

STATE_FILE = "state.json"
PAUSED_FILE = "paused"


PauseReason = Literal[
    "manual",
    "token_failure",
    "restore_failed",
    "restart_failed",
    "switch_failed",
    "rollback_failed",
    "settings_mismatch",
    "state_corrupt",
]
PAUSE_REASON_CODES: tuple[str, ...] = get_args(PauseReason)
PAUSE_REASONS: frozenset[str] = frozenset(PAUSE_REASON_CODES)


class StateCorruptError(Exception):
    """The state file exists but cannot be read as autobump state."""


def default_state_dir(name: str) -> Path:
    """The default autobump state directory on the mini. Tests never call this.

    Arguments:
        name: The directory name under the XDG state home, chosen by the command line entry
            point (the spec gives it in section 2).

    Returns:
        The directory under the XDG state home, which defaults to `~/.local/state`.
    """
    base = os.environ.get("XDG_STATE_HOME")
    root = Path(base) if base else Path.home() / ".local" / "state"
    return root / name


@dataclass
class InstalledInfo:
    """What the tool knows about an engine version it installed."""

    checksum_ok: bool = False
    evaluated: bool = False
    pr: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class PendingMerge:
    """A PR waiting for its merge conditions."""

    guards_json: str = ""
    content_hash: str = ""
    base_sha: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class State:
    """The whole state file. `extra` keeps keys this version does not know."""

    attempted: dict[str, str] = field(default_factory=dict)
    installed: dict[str, InstalledInfo] = field(default_factory=dict)
    pending_merge: dict[int, PendingMerge] = field(default_factory=dict)
    agents_stopped: bool = False
    shadow_completed: int = 0
    token_expiry: date | None = None
    unpushed_result: dict[str, Any] | None = None
    extra: dict[str, Any] = field(default_factory=dict)


_INSTALLED_KEYS = {"checksum_ok", "evaluated", "pr"}
_PENDING_KEYS = {"guards_json", "content_hash", "base_sha"}
_STATE_KEYS = {
    "attempted",
    "installed",
    "pending_merge",
    "agents_stopped",
    "shadow_completed",
    "token_expiry",
    "unpushed_result",
}
_SECRET_WORDS = frozenset({"token", "secret", "password", "credential", "credentials", "apikey"})
_KEY_QUALIFIERS = frozenset({"api", "private", "ssh", "secret", "access"})
_WORD_SPLIT = re.compile(r"[_\-\s]+")


def _secret_like(name: str) -> bool:
    """Whether an unknown field name looks like it holds a secret (whole words only)."""
    words = [w for w in _WORD_SPLIT.split(name.lower()) if w]
    if _SECRET_WORDS.intersection(words):
        return True
    return any(
        w == "key" and i > 0 and words[i - 1] in _KEY_QUALIFIERS for i, w in enumerate(words)
    )


_PR_KEY = re.compile(r"[1-9][0-9]*")


def _split(raw: dict[str, Any], known: set[str]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split a mapping into known fields and extras, dropping secret-looking extra names."""
    extra = {k: v for k, v in raw.items() if k not in known and not _secret_like(k)}
    return {k: v for k, v in raw.items() if k in known}, extra


def _get_dict(raw: dict[str, Any], name: str) -> dict[str, Any]:
    value = raw.get(name, {})
    if not isinstance(value, dict):
        raise TypeError(f"field {name!r} must be an object")
    return value


def _get_bool(raw: dict[str, Any], name: str) -> bool:
    value = raw.get(name, False)
    if not isinstance(value, bool):
        raise TypeError(f"field {name!r} must be a boolean")
    return value


def _get_int(raw: dict[str, Any], name: str) -> int:
    value = raw.get(name, 0)
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(f"field {name!r} must be an integer")
    return value


def _get_optional_int(raw: dict[str, Any], name: str) -> int | None:
    if raw.get(name) is None:
        return None
    return _get_int(raw, name)


def _get_str(raw: dict[str, Any], name: str) -> str:
    value = raw.get(name, "")
    if not isinstance(value, str):
        raise TypeError(f"field {name!r} must be a string")
    return value


def _get_optional_str(raw: dict[str, Any], name: str) -> str | None:
    value = raw.get(name)
    if value is not None and not isinstance(value, str):
        raise TypeError(f"field {name!r} must be a string or null")
    return value


def _decode(raw: dict[str, Any]) -> State:
    known, extra = _split(raw, _STATE_KEYS)
    attempted = _get_dict(known, "attempted")
    for version, outcome in attempted.items():
        if not isinstance(outcome, str):
            raise TypeError(f"field 'attempted' value for {version!r} must be a string")
    installed: dict[str, InstalledInfo] = {}
    for version, entry in _get_dict(known, "installed").items():
        if not isinstance(entry, dict):
            raise TypeError(f"field 'installed' entry {version!r} must be an object")
        k, e = _split(entry, _INSTALLED_KEYS)
        installed[version] = InstalledInfo(
            checksum_ok=_get_bool(k, "checksum_ok"),
            evaluated=_get_bool(k, "evaluated"),
            pr=_get_optional_int(k, "pr"),
            extra=e,
        )
    pending: dict[int, PendingMerge] = {}
    for number, entry in _get_dict(known, "pending_merge").items():
        if not _PR_KEY.fullmatch(number):
            raise ValueError(f"field 'pending_merge' key {number!r} is not a PR number")
        if not isinstance(entry, dict):
            raise TypeError(f"field 'pending_merge' entry {number!r} must be an object")
        k, e = _split(entry, _PENDING_KEYS)
        pending[int(number)] = PendingMerge(
            guards_json=_get_str(k, "guards_json"),
            content_hash=_get_str(k, "content_hash"),
            base_sha=_get_optional_str(k, "base_sha"),
            extra=e,
        )
    expiry = known.get("token_expiry")
    if expiry is not None and not isinstance(expiry, str):
        raise TypeError("field 'token_expiry' must be an ISO date string or null")
    try:
        token_expiry = date.fromisoformat(expiry) if expiry is not None else None
    except ValueError as exc:
        raise ValueError(f"field 'token_expiry' is not an ISO date: {exc}") from exc
    unpushed = known.get("unpushed_result")
    if unpushed is not None and not isinstance(unpushed, dict):
        raise TypeError("field 'unpushed_result' must be an object or null")
    return State(
        attempted=dict(attempted),
        installed=installed,
        pending_merge=pending,
        agents_stopped=_get_bool(known, "agents_stopped"),
        shadow_completed=_get_int(known, "shadow_completed"),
        token_expiry=token_expiry,
        unpushed_result=unpushed,
        extra=extra,
    )


def _encode(state: State) -> dict[str, Any]:
    out: dict[str, Any] = dict(state.extra)
    out.update(
        attempted=state.attempted,
        installed={
            v: {**i.extra, "checksum_ok": i.checksum_ok, "evaluated": i.evaluated, "pr": i.pr}
            for v, i in state.installed.items()
        },
        pending_merge={
            str(n): {
                **p.extra,
                "guards_json": p.guards_json,
                "content_hash": p.content_hash,
                "base_sha": p.base_sha,
            }
            for n, p in state.pending_merge.items()
        },
        agents_stopped=state.agents_stopped,
        shadow_completed=state.shadow_completed,
        token_expiry=state.token_expiry.isoformat() if state.token_expiry else None,
        unpushed_result=state.unpushed_result,
    )
    return out


def _atomic_write(path: Path, text: str) -> None:
    """Write text to path atomically. A directory this call creates is mode 0700."""
    parent = path.parent
    if not parent.exists():
        parent.parent.mkdir(parents=True, exist_ok=True)
        parent.mkdir(mode=0o700, exist_ok=True)
        parent.chmod(0o700)  # the umask may have narrowed the mode, never widened it
    fd, tmp = tempfile.mkstemp(dir=parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        handle = os.fdopen(fd, "w", encoding="utf-8")
        fd = -1  # the file object owns the descriptor now
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        if fd >= 0:  # fdopen itself failed, so nothing else will close it
            with contextlib.suppress(OSError):
                os.close(fd)
        Path(tmp).unlink(missing_ok=True)
        raise


class StateStore:
    """Reads and writes `state.json` in one directory."""

    def __init__(self, dir: Path) -> None:
        """Remember the directory. Nothing is written until `save`.

        Arguments:
            dir: The state directory. Created on the first save.
        """
        self._dir = Path(dir)

    @property
    def path(self) -> Path:
        """The state file path."""
        return self._dir / STATE_FILE

    def load(self) -> State:
        """Read the state, or defaults when the file does not exist yet.

        Returns:
            The state.

        Raises:
            StateCorruptError: The file is not valid autobump state. The message names it.
        """
        try:
            try:
                text = self.path.read_text(encoding="utf-8")
            except FileNotFoundError:
                return State()
            raw = json.loads(text)
            if not isinstance(raw, dict):
                raise TypeError("top level is not an object")
            return _decode(raw)
        except (ValueError, TypeError, OSError) as exc:
            raise StateCorruptError(f"autobump state file {self.path} is corrupt: {exc}") from exc

    def save(self, state: State) -> None:
        """Write the state atomically.

        Arguments:
            state: The state to write.
        """
        _atomic_write(self.path, json.dumps(_encode(state), indent=2, sort_keys=True) + "\n")


def paused(dir: Path) -> bool:
    """Whether the `paused` kill switch file exists.

    Arguments:
        dir: The state directory.

    Returns:
        True when paused.
    """
    return (Path(dir) / PAUSED_FILE).exists()


def set_paused(dir: Path, reason: PauseReason) -> None:
    """Write the `paused` file with a fixed reason code.

    Arguments:
        dir: The state directory.
        reason: One of `PAUSE_REASONS`. Free text is refused so the file never carries a secret.

    Raises:
        ValueError: The reason is not a known code.
    """
    if reason not in PAUSE_REASONS:
        raise ValueError(f"unknown pause reason {reason!r}")
    _atomic_write(Path(dir) / PAUSED_FILE, reason + "\n")


def clear_paused(dir: Path) -> None:
    """Remove the `paused` file. Does nothing when it is absent.

    Arguments:
        dir: The state directory.
    """
    (Path(dir) / PAUSED_FILE).unlink(missing_ok=True)
