# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The run environment shared by the autobump commands (#53).

`AutobumpEnv` bundles everything a command touches outside its own arguments, so tests inject
fakes for all of it: the state store, the lock path, launchd, Ollama, the process table, the
clock, the Ollama link, the attention-issue request and the command runner. It satisfies
`token.FailClosedEnv` (`state_dir` and `run`).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from orchestrator.eval.autobump.lock import ProcInfo
from orchestrator.eval.autobump.runner import Runner
from orchestrator.eval.autobump.services import Launchctl, OllamaClient
from orchestrator.eval.autobump.state import StateStore

LABEL_PREFIX = "com.doyled-it.sotto"


class Clock(Protocol):
    """Time, injected so tests never wait."""

    def now(self) -> datetime:
        """Return the current timezone-aware instant."""
        ...

    def sleep(self, seconds: float) -> None:
        """Wait for a number of seconds."""
        ...


class SystemClock:
    """The production `Clock`."""

    def now(self) -> datetime:
        """Return the current UTC instant."""
        return datetime.now(UTC)

    def sleep(self, seconds: float) -> None:
        """Wait for a number of seconds."""
        time.sleep(seconds)


def _ignore_resolution(reason: str) -> None:
    """The default `AutobumpEnv.resolve`: nothing is closed."""


@dataclass(frozen=True)
class AutobumpEnv:
    """Everything an autobump command reaches outside itself.

    Arguments:
        state: The state store.
        state_dir: The state directory (holds `paused`); the directory `state` was built on.
        lock_path: The run lock file.
        launchctl: The launchd client.
        ollama: The local Ollama client.
        proc: Process facts for lock staleness.
        clock: Time and sleeping.
        link_path: The Ollama link, `ollama-<version>` being its target directory name.
        notify: Requests the attention issue with a fixed reason code (no free text, no paths).
            The GitHub client is injected here; commands never import one.
        run: The command runner.
        recommended_model: Returns the recommended model tag from the packaged comparison data.
        ollama_label: The live Ollama agent label.
        orchestrator_label: The orchestrator agent label.
        sidecar_label: The sidecar agent label.
        candidate_label: The transient candidate job label.
        resolve: Asks that the attention issue be closed after a clean outcome, with a fixed
            reason code (no free text, no paths). Defaults to doing nothing; the GitHub path is
            bound here like `notify`.
    """

    state: StateStore
    state_dir: Path
    lock_path: Path
    launchctl: Launchctl
    ollama: OllamaClient
    proc: ProcInfo
    clock: Clock
    link_path: Path
    notify: Callable[[str], None]
    run: Runner
    recommended_model: Callable[[], str]
    ollama_label: str = f"{LABEL_PREFIX}.ollama"
    orchestrator_label: str = f"{LABEL_PREFIX}.orchestrator"
    sidecar_label: str = f"{LABEL_PREFIX}.sidecar"
    candidate_label: str = f"{LABEL_PREFIX}.autobump-candidate"
    resolve: Callable[[str], None] = _ignore_resolution
