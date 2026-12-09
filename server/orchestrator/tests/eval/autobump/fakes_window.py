# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Fakes for the measurement window tests (#53). Nothing here touches launchd or the network."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from orchestrator.eval.autobump.runner import RunResult

from .fakes import FakeLaunchctl, FakeOllama

FOOTPRINT = (
    "======================================================================\n"
    "ollama [4243]: 64-bit    Footprint: 512 MB (16384 bytes per page)\n"
    "======================================================================\n"
)
SWAP = "vm.swapusage: total = 4096.00M  used = 1024.50M  free = 3071.50M  (encrypted)\n"


class WindowLaunchctl(FakeLaunchctl):
    """A `FakeLaunchctl` that also accepts the transient candidate job."""

    def __init__(
        self,
        loaded: set[str] | None = None,
        fail: set[str] | None = None,
        on_call: Callable[[str, str], None] | None = None,
    ) -> None:
        super().__init__(loaded, fail, on_call)
        self.submitted: list[tuple[str, str, dict[str, str]]] = []

    def submit_candidate(self, label: str, binary: str, env: dict[str, str]) -> None:
        self._do("submit", label)
        self.submitted.append((label, binary, dict(env)))
        self.loaded.add(label)


class EngineOllama(FakeOllama):
    """An Ollama fake whose version follows which job is serving.

    Arguments:
        live: The version the live agent serves.
        candidate: The version the candidate job serves.
        launchctl: The fake launchd the jobs are loaded in.
        candidate_label: The label of the candidate job.
        resident: Models always reported resident.
    """

    def __init__(
        self,
        live: str,
        candidate: str,
        launchctl: WindowLaunchctl,
        candidate_label: str,
        resident: list[str],
    ) -> None:
        super().__init__(live, resident)
        self.live = live
        self.candidate = candidate
        self.launchctl = launchctl
        self.candidate_label = candidate_label

    def version(self) -> str:
        if self.launchctl.is_loaded(self.candidate_label):
            return self.candidate
        return self.live


class SamplerRunner:
    """A command runner answering `pgrep`, `footprint` and `sysctl` with recorded text."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.pgrep_output = "4243\n"

    def __call__(
        self,
        argv: Sequence[str],
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        input: str | None = None,
    ) -> RunResult:
        self.calls.append(list(argv))
        if argv[0] == "pgrep":
            return RunResult(0, self.pgrep_output)
        if argv[0] == "footprint":
            return RunResult(0, FOOTPRINT)
        if argv[0] == "sysctl":
            return RunResult(0, SWAP)
        return RunResult(1, "")
