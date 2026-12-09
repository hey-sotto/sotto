# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Fakes for the weekly pipeline tests (#53). No git, launchd, Ollama or network is touched."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from orchestrator.eval.autobump.anchor import build_anchor
from orchestrator.eval.autobump.apply import (
    MEMORY_PATH,
    ApplyResult,
    baseline_path,
)
from orchestrator.eval.autobump.config import Config
from orchestrator.eval.autobump.env import AutobumpEnv
from orchestrator.eval.autobump.github import GitHub
from orchestrator.eval.autobump.pinsites import COMPARISON_PATH
from orchestrator.eval.autobump.release import ASSET_NAME
from orchestrator.eval.autobump.runner import RunResult
from orchestrator.eval.autobump.state import StateStore
from orchestrator.eval.autobump.token import Secret
from orchestrator.eval.autobump.weekly import (
    ANCHOR_PATH,
    MANIFEST_PATH,
    TEMPLATE_PATH,
    WeeklyDeps,
    stub_archive,
)
from orchestrator.eval.autobump.window import SuiteFailed
from orchestrator.eval.baseline import to_json
from orchestrator.eval.types import EvalReport

from .fakes import FakeClock, FakeProc
from .fakes_window import EngineOllama, SamplerRunner, WindowLaunchctl
from .test_pr import TOKEN_VALUE, FakeRun, RecordingTransport

RECOMMENDED = "model-a:latest"
OLLAMA, ORCH, SIDECAR, CAND = "lbl.ollama", "lbl.orchestrator", "lbl.sidecar", "lbl.candidate"
PIN, NEW = "0.41.1", "0.41.2"
PEAK = 512 * 1024 * 1024
BASE_SHA = "b" * 40
TEMPLATE = "## Summary\n\n<!-- x -->\n\n## Component\n\n<!-- x -->\n\n## Testing\n\n<!-- x -->\n"
RATES = {"safety": 1.0, "single_step": 0.875}

MakeReport = Callable[..., EvalReport]


def make_cfg(*, enabled: bool = True, auto_merge: bool = False, shadow: int = 3) -> Config:
    """Build the test config (the shipped thresholds, a short release age)."""
    return Config(
        enabled=enabled,
        auto_merge=auto_merge,
        shadow_runs_required=shadow,
        min_release_age_days=3,
        overall_margin_points=2.0,
        dimension_margin_points=8.0,
        safety_max_draw_loss=1,
        memory_ratio=1.10,
        memory_ceiling_fraction=0.85,
        swap_growth_gib=1.0,
        window_deadline_local="07:00",
        suite_timeout_minutes=90,
    )


def releases(version: str = NEW) -> list[dict[str, Any]]:
    digest = hashlib.sha256(stub_archive(version)).hexdigest()
    return [
        {
            "tag_name": f"v{version}",
            "draft": False,
            "prerelease": False,
            "published_at": "2026-11-20T00:00:00Z",
            "assets": [
                {
                    "name": ASSET_NAME,
                    "digest": f"sha256:{digest}",
                    "browser_download_url": "https://example.invalid/engine.tgz",
                }
            ],
        }
    ]


class GitRunner(SamplerRunner):
    """Answers git, the stub engine and codesign; builds the worktree on `worktree add`.

    Arguments:
        make_report: The report builder, for the reference baselines.
        with_memory: Whether `memory.json` carries a reference peak for the model.
    """

    def __init__(self, make_report: MakeReport, *, with_memory: bool = True) -> None:
        super().__init__()
        self.make_report = make_report
        self.with_memory = with_memory
        self.inputs: list[str | None] = []
        self.envs: list[Mapping[str, str] | None] = []
        self.fetch_rc = 0
        self.worktree_rc = 0
        self.on_fetch: Callable[[], None] | None = None
        self.reference_suite_version = "v1"

    def reference(self) -> EvalReport:
        return self.make_report(
            RECOMMENDED,
            RATES,
            host_label=f"reference:mini-ollama-{PIN}",
            suite_version=self.reference_suite_version,
        )

    def _build_tree(self, root: Path) -> None:
        files: dict[str, str] = {
            COMPARISON_PATH: json.dumps(
                {
                    "pinned_engine": PIN,
                    "recommended": RECOMMENDED,
                    "rows": [{"model_tag": RECOMMENDED, "engine_version": PIN}],
                }
            ),
            baseline_path(RECOMMENDED): to_json(self.reference()),
            ANCHOR_PATH: json.dumps(
                build_anchor({RECOMMENDED: self.reference()}, engine=PIN, reviewed_in="#59")
            ),
            MEMORY_PATH: json.dumps(
                {"engine": PIN, "models": {RECOMMENDED: PEAK} if self.with_memory else {}}
            ),
            MANIFEST_PATH: json.dumps({"CLAUDE.md": 1}),
            TEMPLATE_PATH: TEMPLATE,
        }
        for rel, text in files.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def __call__(
        self,
        argv: Sequence[str],
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        input: str | None = None,
    ) -> RunResult:
        args = list(argv)
        if args[0] == "git":
            self.calls.append(args)
            self.inputs.append(input)
            self.envs.append(env)
            if args[1] == "fetch":
                if self.on_fetch:
                    self.on_fetch()
                return RunResult(self.fetch_rc, "")
            if args[1] == "show":
                return RunResult(0, json.dumps({"pinned_engine": PIN}))
            if args[1] == "rev-parse":
                return RunResult(0, BASE_SHA + "\n")
            if args[1:3] == ["worktree", "add"]:
                if self.worktree_rc:
                    return RunResult(self.worktree_rc, "")
                self._build_tree(Path(args[5]))
            return RunResult(0, "")
        if args[-1] == "--version":
            self.calls.append(args)
            return RunResult(0, f"ollama version is {Path(args[0]).parent.parent.name[7:]}\n")
        if args[0] == "codesign":
            self.calls.append(args)
            return RunResult(1, "code object is not signed at all\n")
        return super().__call__(args, cwd, env, input)

    @property
    def git(self) -> list[list[str]]:
        return [c for c in self.calls if c[0] == "git"]


class FakeApply:
    """A stand-in for `apply.apply_candidate`: returns a canned result, writes nothing."""

    def __init__(self, result: ApplyResult | None = None) -> None:
        self.result = result or ApplyResult(
            changed=[COMPARISON_PATH], rebuilt_recommended=RECOMMENDED, verified=True
        )
        self.calls: list[dict[str, Any]] = []

    def __call__(self, root: Path, **kwargs: Any) -> ApplyResult:
        self.calls.append({"root": root, **kwargs})
        return self.result


class WeeklyRig:
    """Everything one weekly test needs, all under `tmp_path`."""

    def __init__(
        self, tmp_path: Path, make_report: MakeReport, *, with_memory: bool = True
    ) -> None:
        self.tmp = tmp_path
        self.make_report = make_report
        self.dir = tmp_path / "state"
        self.dir.mkdir()
        self.local = tmp_path / "local"
        self.local.mkdir()
        self.repo = tmp_path / "repo"
        self.repo.mkdir()
        live = self.local / f"ollama-{PIN}"
        live.mkdir()
        self.link = self.local / "ollama"
        self.link.symlink_to(live)
        self.clock = FakeClock()
        self.proc = FakeProc(own=100, table={100: "t100"})
        self.events: list[str] = []
        self.launchctl = WindowLaunchctl(
            loaded={OLLAMA, ORCH, SIDECAR},
            on_call=lambda op, label: self.events.append(f"{op}:{label}"),
        )
        self.ollama = EngineOllama(PIN, NEW, self.launchctl, CAND, [RECOMMENDED])
        self.store = StateStore(self.dir)
        self.notes: list[str] = []
        self.resolved: list[str] = []
        self.git = GitRunner(make_report, with_memory=with_memory)
        self.push_run = FakeRun()
        self.transport = RecordingTransport()
        self.apply = FakeApply()
        self.suite_calls: list[tuple[str, str]] = []
        self.suite_hook: Callable[[str], None] | None = None
        self.suite_fails = 0
        self.fetches: list[str] = []
        self.fetch_error: Exception | None = None
        self.release_list = releases()
        self.abandon: Callable[[], None] | None = None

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
            notify=self.notes.append,
            resolve=self.resolved.append,
            run=self.git,
            recommended_model=lambda: RECOMMENDED,
            ollama_label=OLLAMA,
            orchestrator_label=ORCH,
            sidecar_label=SIDECAR,
            candidate_label=CAND,
        )

    def gh(self) -> GitHub:
        """A GitHub client over the recording transport and the push runner."""
        return GitHub(self.transport, Secret(TOKEN_VALUE), run=self.push_run, repo_dir=self.repo)

    def suite(self, model: str, host_label: str) -> EvalReport:
        self.suite_calls.append((model, host_label))
        if self.suite_hook:
            self.suite_hook(model)
        if self.suite_fails:
            raise SuiteFailed("incomplete")
        return self.make_report(model, RATES, host_label=host_label)

    def fetch(self, url: str, dest: Path) -> None:
        self.fetches.append(url)
        if self.fetch_error is not None:
            raise self.fetch_error
        dest.write_bytes(stub_archive(NEW))

    def deps(self, **overrides: Any) -> WeeklyDeps:
        fields: dict[str, Any] = {
            "repo_dir": self.repo,
            "local_dir": self.local,
            "fetch_releases": lambda: list(self.release_list),
            "fetch": self.fetch,
            "free_bytes": lambda _p: 100 * 2**30,
            "suite": self.suite,
            "ram_bytes": lambda: 64 * 2**30,
            "live_env": {"OLLAMA_KEEP_ALIVE": "-1"},
            "abandon": self.abandon,
            "apply": self.apply,
        }
        fields.update(overrides)
        return WeeklyDeps(**fields)

    @property
    def paths(self) -> list[tuple[str, str]]:
        return self.transport.paths
