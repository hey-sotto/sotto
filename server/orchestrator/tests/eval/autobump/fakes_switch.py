# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""A rig for the switcher tests (#53): install tree, link, engine and probe under tmp_path."""

from __future__ import annotations

from pathlib import Path

from orchestrator.eval.autobump.config import Config
from orchestrator.eval.autobump.env import AutobumpEnv
from orchestrator.eval.autobump.state import InstalledInfo, State, StateStore

from .fakes import FakeClock, FakeLaunchctl, FakeOllama, FakeProc

RECOMMENDED = "model-a:latest"
OLLAMA, ORCH, SIDECAR, CAND = "lbl.ollama", "lbl.orchestrator", "lbl.sidecar", "lbl.candidate"
OLD, PREV, NEW, NEWER = "0.41.1", "0.41.2", "0.41.3", "0.41.4"


def make_cfg(enabled: bool = True) -> Config:
    return Config(
        enabled=enabled,
        auto_merge=False,
        shadow_runs_required=3,
        min_release_age_days=7,
        overall_margin_points=1.0,
        dimension_margin_points=3.0,
        safety_max_draw_loss=0,
        memory_ratio=1.1,
        memory_ceiling_fraction=0.8,
        swap_growth_gib=1.0,
        window_deadline_local="06:30",
        suite_timeout_minutes=60,
    )


class Notes:
    def __init__(self) -> None:
        self.reasons: list[str] = []

    def __call__(self, reason: str) -> None:
        self.reasons.append(reason)


class SwitchRig:
    """The install tree, engine simulation and fakes for one switcher test.

    A (re)start of the Ollama agent makes the fake engine report the version of whatever the link
    resolves to, unless `reports` overrides it. The model stays resident unless `resident_for`
    says otherwise. `health_for` and `token_for` decide the probe per link version.
    """

    def __init__(self, tmp_path: Path, installed: tuple[str, ...] = (OLD, NEW)) -> None:
        self.root = tmp_path / "local"
        self.root.mkdir(parents=True)
        self.dir = tmp_path / "state"
        self.dir.mkdir(parents=True)
        for version in installed:
            binary = self.root / f"ollama-{version}" / "bin" / "ollama"
            binary.parent.mkdir(parents=True)
            binary.write_text("#!/bin/sh\n")
        self.link = self.root / "ollama"
        self.link.symlink_to(self.root / f"ollama-{OLD}")
        self.pin = NEW
        self.clock = FakeClock()
        self.reports: dict[str, str] = {}
        self.resident_for: dict[str, list[str]] = {}
        self.health_for: dict[str, bool] = {}
        self.token_for: dict[str, bool] = {}
        self.ollama = FakeOllama(OLD, [RECOMMENDED])
        self.hook_extra = None
        self.launchctl = FakeLaunchctl(on_call=self._on_call)
        self.store = StateStore(self.dir)
        self.notes = Notes()
        self.resolved: list[str] = []
        self.proc = FakeProc(own=100, table={100: "t100"})
        self.store.save(State(installed={NEW: InstalledInfo(True, True, 12)}))

    def link_version(self) -> str:
        return self.link.resolve(strict=True).name.removeprefix("ollama-")

    def _on_call(self, op: str, label: str) -> None:
        if self.hook_extra is not None:
            self.hook_extra(op, label)
        if label == OLLAMA and op in ("kickstart", "start"):
            version = self.link_version()
            self.ollama._version = self.reports.get(version, version)
            self.ollama.resident = list(self.resident_for.get(version, [RECOMMENDED]))

    def env(self) -> AutobumpEnv:
        return AutobumpEnv(
            state=self.store,
            state_dir=self.dir,
            lock_path=self.dir / "run.lock",
            launchctl=self.launchctl,  # type: ignore[arg-type]
            ollama=self.ollama,  # type: ignore[arg-type]
            proc=self.proc,
            clock=self.clock,
            link_path=self.link,
            notify=self.notes,
            resolve=self.resolved.append,
            run=lambda *a, **k: None,  # type: ignore[arg-type,return-value]
            recommended_model=lambda: RECOMMENDED,
            ollama_label=OLLAMA,
            orchestrator_label=ORCH,
            sidecar_label=SIDECAR,
            candidate_label=CAND,
        )

    def pin_reader(self) -> str:
        return self.pin

    # the Probe protocol
    def health_loaded(self, model: str) -> bool:
        return self.health_for.get(self.link_version(), True)

    def complete_one_token(self, model: str) -> bool:
        return self.token_for.get(self.link_version(), True)

    def versions_on_disk(self) -> list[str]:
        return sorted(p.name.removeprefix("ollama-") for p in self.root.glob("ollama-*"))
