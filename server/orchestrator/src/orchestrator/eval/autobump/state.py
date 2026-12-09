# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The autobump state file and the `paused` kill switch (#53).

State lives in one directory that the caller passes in. The module never resolves the real
home on its own; `default_state_dir` is the documented default for the CLI only. Every write is
atomic (temp file in the same directory, then `os.replace`). The file holds no token or secret.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

STATE_FILE = "state.json"
PAUSED_FILE = "paused"


class StateCorruptError(Exception):
    """The state file exists but cannot be read as autobump state."""


def default_state_dir() -> Path:
    """The default state directory on the mini. Tests never call this.

    Returns:
        The `autobump` directory under the XDG state home, which defaults to
        `~/.local/state`.
    """
    base = os.environ.get("XDG_STATE_HOME")
    root = Path(base) if base else Path.home() / ".local" / "state"
    return root / ("sotto" + "-autobump")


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
_PENDING_KEYS = {"guards_json", "content_hash"}
_STATE_KEYS = {
    "attempted",
    "installed",
    "pending_merge",
    "agents_stopped",
    "shadow_completed",
    "token_expiry",
    "unpushed_result",
}


def _split(raw: dict[str, Any], known: set[str]) -> tuple[dict[str, Any], dict[str, Any]]:
    return (
        {k: v for k, v in raw.items() if k in known},
        {k: v for k, v in raw.items() if k not in known},
    )


def _decode(raw: dict[str, Any]) -> State:
    known, extra = _split(raw, _STATE_KEYS)
    installed: dict[str, InstalledInfo] = {}
    for version, entry in known.get("installed", {}).items():
        k, e = _split(entry, _INSTALLED_KEYS)
        installed[version] = InstalledInfo(
            checksum_ok=bool(k.get("checksum_ok", False)),
            evaluated=bool(k.get("evaluated", False)),
            pr=k.get("pr"),
            extra=e,
        )
    pending: dict[int, PendingMerge] = {}
    for number, entry in known.get("pending_merge", {}).items():
        k, e = _split(entry, _PENDING_KEYS)
        pending[int(number)] = PendingMerge(
            guards_json=str(k.get("guards_json", "")),
            content_hash=str(k.get("content_hash", "")),
            extra=e,
        )
    expiry = known.get("token_expiry")
    return State(
        attempted={str(k): str(v) for k, v in known.get("attempted", {}).items()},
        installed=installed,
        pending_merge=pending,
        agents_stopped=bool(known.get("agents_stopped", False)),
        shadow_completed=int(known.get("shadow_completed", 0)),
        token_expiry=date.fromisoformat(expiry) if expiry else None,
        unpushed_result=known.get("unpushed_result"),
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
            str(n): {**p.extra, "guards_json": p.guards_json, "content_hash": p.content_hash}
            for n, p in state.pending_merge.items()
        },
        agents_stopped=state.agents_stopped,
        shadow_completed=state.shadow_completed,
        token_expiry=state.token_expiry.isoformat() if state.token_expiry else None,
        unpushed_result=state.unpushed_result,
    )
    return out


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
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
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return State()
        try:
            raw = json.loads(text)
            if not isinstance(raw, dict):
                raise TypeError("top level is not an object")
            return _decode(raw)
        except (ValueError, TypeError, AttributeError) as exc:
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


def set_paused(dir: Path, reason: str) -> None:
    """Write the `paused` file with a reason.

    Arguments:
        dir: The state directory.
        reason: Why the tool paused itself. Must not contain a secret.
    """
    _atomic_write(Path(dir) / PAUSED_FILE, reason + "\n")


def clear_paused(dir: Path) -> None:
    """Remove the `paused` file. Does nothing when it is absent.

    Arguments:
        dir: The state directory.
    """
    (Path(dir) / PAUSED_FILE).unlink(missing_ok=True)
