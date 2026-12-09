# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Weekly pipeline tests (#53, spec sections 2 to 10). Everything outside is a fake."""

from __future__ import annotations

import sys
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest

from orchestrator.eval.autobump import lock
from orchestrator.eval.autobump.apply import ApplyResult
from orchestrator.eval.autobump.pr_text import REVIEW_LABEL
from orchestrator.eval.autobump.runner import RunResult
from orchestrator.eval.autobump.state import State, set_paused
from orchestrator.eval.autobump.weekly import ProcessSuiteRunner, bounded, run_weekly
from orchestrator.eval.autobump.window import SuiteFailed
from orchestrator.eval.baseline import to_json
from orchestrator.eval.types import EvalReport

from .fakes_weekly import (
    NEW,
    PEAK,
    RATES,
    RECOMMENDED,
    FakeApply,
    MakeReport,
    WeeklyRig,
    make_cfg,
)
from .test_pr import FakeRun


@pytest.fixture
def rig(tmp_path: Path, make_report: MakeReport, monkeypatch: pytest.MonkeyPatch) -> WeeklyRig:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return WeeklyRig(tmp_path, make_report)


def go(rig: WeeklyRig, **kwargs):  # type: ignore[no-untyped-def]
    cfg = kwargs.pop("cfg", None) or make_cfg()
    deps = kwargs.pop("deps", None) or rig.deps()
    return run_weekly(env=rig.env(), gh=rig.gh(), cfg=cfg, deps=deps, **kwargs)


def posts(rig: WeeklyRig, suffix: str) -> list[tuple[str, str]]:
    return [(m, p) for m, p in rig.paths if m == "POST" and p.endswith(suffix)]


def sent_text(rig: WeeklyRig) -> str:
    return " ".join(
        (body or b"").decode() for method, _u, _h, body in rig.transport.calls if method == "POST"
    )


# ---------------------------------------------------------------------------
# Stand-down and discovery
# ---------------------------------------------------------------------------


def test_no_candidate_exits_quietly(rig: WeeklyRig) -> None:
    rig.release_list = []
    result = go(rig)
    assert result.status == "no_candidate"
    assert rig.launchctl.calls == []
    assert [m for m, _ in rig.paths if m != "GET"] == []
    assert not (rig.dir / "run.lock").exists()


def test_no_candidate_run_does_not_increment_shadow_completed(rig: WeeklyRig) -> None:
    rig.release_list = []
    go(rig)
    assert rig.store.load().shadow_completed == 0


def test_paused_file_makes_weekly_stand_down_before_any_stop(rig: WeeklyRig) -> None:
    set_paused(rig.dir, "manual")
    result = go(rig)
    assert result.status == "paused"
    assert rig.launchctl.calls == []
    assert rig.transport.calls == []
    assert rig.git.calls == []
    assert not (rig.dir / "run.lock").exists()


def test_enabled_false_makes_weekly_stand_down_before_any_stop(rig: WeeklyRig) -> None:
    result = go(rig, cfg=make_cfg(enabled=False))
    assert result.status == "disabled"
    assert rig.launchctl.calls == []
    assert rig.transport.calls == []
    assert rig.git.calls == []


def test_live_switch_lock_makes_weekly_stand_down(rig: WeeklyRig) -> None:
    lock.acquire(
        rig.dir / "switch.lock",
        phase="switching",
        deadline=rig.clock.now() + timedelta(hours=1),
        proc=rig.proc,
    )
    result = go(rig)
    assert result.status == "switch_lock"
    assert rig.launchctl.calls == []
    assert rig.transport.calls == []


def test_same_version_not_retried_without_force(rig: WeeklyRig) -> None:
    rig.store.save(State(attempted={NEW: "deadline"}))
    assert go(rig).status == "no_candidate"
    assert rig.launchctl.calls == []
    forced = go(rig, force_version=NEW)
    assert forced.status == "pr_opened"
    assert forced.version == NEW


def test_dead_token_fails_closed_before_any_stop(rig: WeeklyRig) -> None:
    rig.transport.handler = lambda m, p, b: (401, {})
    result = go(rig)
    assert result.status == "token_failure"
    assert rig.launchctl.calls == []
    assert (rig.dir / "paused").exists()


# ---------------------------------------------------------------------------
# Install, window and the no-PR outcomes
# ---------------------------------------------------------------------------


def test_download_failure_aborts_before_touching_agents(rig: WeeklyRig) -> None:
    rig.fetch_error = OSError("no route")
    result = go(rig)
    assert (result.status, result.reason) == ("no_pr", "download_failed")
    assert rig.launchctl.calls == []
    assert rig.store.load().attempted[NEW] == "download_failed"
    assert posts(rig, "/issues")
    assert posts(rig, "/pulls") == []
    assert rig.push_run.pushes == []


def test_double_suite_failure_opens_no_pr(rig: WeeklyRig) -> None:
    rig.suite_fails = 5
    result = go(rig)
    assert (result.status, result.reason) == ("no_pr", "suite_failed")
    assert len(rig.suite_calls) == 2
    assert RECOMMENDED in sent_text(rig)
    assert posts(rig, "/pulls") == []
    assert rig.push_run.pushes == []
    assert rig.apply.calls == []  # guards never run on an unusable window
    assert rig.launchctl.loaded >= {"lbl.ollama", "lbl.orchestrator", "lbl.sidecar"}
    assert not (rig.dir / "run.lock").exists()


def test_deadline_opens_no_pr_and_comments(rig: WeeklyRig) -> None:
    rig.clock.advance(hours=5, minutes=20)
    rig.suite_hook = lambda _m: rig.clock.advance(minutes=80)
    result = go(rig)
    assert (result.status, result.reason) == ("no_pr", "deadline")
    assert posts(rig, "/pulls") == []
    assert rig.push_run.pushes == []
    assert "deadline" in sent_text(rig)
    assert rig.store.load().attempted[NEW] == "deadline"


def test_verification_failure_pushes_nothing(rig: WeeklyRig) -> None:
    rig.apply = FakeApply(
        ApplyResult(
            changed=["server/x.py"],
            rebuilt_recommended=RECOMMENDED,
            verified=False,
            failure="changed outside the allowlist: ['server/x.py']",
        )
    )
    result = go(rig)
    assert (result.status, result.reason) == ("no_pr", "verification_failed")
    assert rig.push_run.pushes == []
    assert posts(rig, "/pulls") == []
    assert "allowlist" in sent_text(rig)
    assert "server/x.py" not in sent_text(rig)
    assert rig.store.load().attempted[NEW] == "verification_failed"
    assert not any(c[1] == "commit" for c in rig.git.git)


# ---------------------------------------------------------------------------
# The PR
# ---------------------------------------------------------------------------


def test_run_that_opened_a_pr_increments_shadow_completed_once(rig: WeeklyRig) -> None:
    result = go(rig)
    assert result.status == "pr_opened"
    assert result.guards is not None and result.guards.passed, result.guards
    assert result.shadow_counted
    state = rig.store.load()
    assert state.shadow_completed == 1
    assert state.attempted[NEW] == "pr_guards_passed"
    assert state.installed[NEW].evaluated is True
    assert state.installed[NEW].pr == result.pr_number
    assert go(rig).status == "no_candidate"  # the same version is not run twice
    assert rig.store.load().shadow_completed == 1


def test_shadow_run_never_requests_merge(rig: WeeklyRig) -> None:
    result = go(rig)
    assert result.status == "pr_opened"
    assert not any(m in ("PUT",) for m, _ in rig.paths)
    assert not any(p.endswith("/merge") for _, p in rig.paths)
    assert not result.merged
    assert not any(p.endswith(f"/pulls/{result.pr_number}") for m, p in rig.paths if m == "GET")


def test_pr_is_cut_from_origin_main_and_commits_neutrally(rig: WeeklyRig) -> None:
    go(rig)
    adds = [c for c in rig.git.git if c[1:3] == ["worktree", "add"]]
    assert (
        adds and adds[0][3:5] == ["-B", f"autobump/ollama-{NEW}"] and adds[0][-1] == "origin/main"
    )
    commit_at = next(i for i, c in enumerate(rig.git.git) if c[1] == "commit")
    assert "--no-verify" in rig.git.git[commit_at]
    message = next(i for i in rig.git.inputs if i and i.startswith("chore(eval)"))
    assert f"pin the engine to Ollama {NEW}" in message
    assert "Co-Authored-By" not in message
    env = next(e for c, e in zip(rig.git.git, rig.git.envs, strict=True) if c[1] == "commit")
    assert env is not None and env["GIT_AUTHOR_EMAIL"] == env["GIT_COMMITTER_EMAIL"]
    assert env["GIT_AUTHOR_NAME"] == "autobump"
    pushes = rig.push_run.pushes
    assert (
        len(pushes) == 1
        and pushes[0][0][-1] == f"refs/heads/autobump/ollama-{NEW}:refs/heads/autobump/ollama-{NEW}"
    )
    created = next(b for m, u, _h, b in rig.transport.calls if m == "POST" and u.endswith("/pulls"))
    assert b"autobump/ollama-" in created
    assert rig.apply.calls[0]["version"] == NEW
    assert rig.apply.calls[0]["peaks"] == {RECOMMENDED: PEAK}


def test_tripped_guard_opens_review_pr(tmp_path: Path, make_report: MakeReport) -> None:
    rig = WeeklyRig(tmp_path, make_report, with_memory=False)  # no reference peak: a guard 3 trip
    result = go(rig)
    assert result.status == "pr_opened"
    assert result.guards is not None and not result.guards.passed
    assert REVIEW_LABEL in sent_text(rig)
    state = rig.store.load()
    assert state.attempted[NEW] == "pr_needs_review"
    assert state.pending_merge == {}
    assert state.shadow_completed == 1
    assert rig.push_run.pushes


def test_github_unreachable_stores_result_for_tend(rig: WeeklyRig) -> None:
    rig.push_run = FakeRun(result=RunResult(1, "unreachable"))
    result = go(rig)
    assert result.status == "unpushed"
    state = rig.store.load()
    stored = state.unpushed_result
    assert stored is not None
    assert set(stored) == {"version", "body", "guards", "content_hash", "base_sha"}
    assert stored["version"] == NEW and stored["base_sha"] == "b" * 40
    assert stored["guards"]["passed"] is True
    assert posts(rig, "/pulls") == []
    assert state.shadow_completed == 0


def test_unpushed_result_survives_a_failing_pr_call(rig: WeeklyRig) -> None:
    def handler(method: str, path: str, body):  # type: ignore[no-untyped-def]
        if method == "POST" and path.endswith("/pulls"):
            return 502, {}
        return 200, [] if method == "GET" else {}

    rig.transport.handler = handler
    assert go(rig).status == "unpushed"
    assert rig.store.load().unpushed_result is not None


def test_auto_merge_polls_for_the_merge(rig: WeeklyRig) -> None:
    rig.store.save(State(shadow_completed=3))
    result = go(rig, cfg=make_cfg(auto_merge=True, shadow=3))
    assert result.status == "pr_opened"
    assert not result.shadow_counted
    assert any(
        m == "GET" and p.endswith(f"/pulls/{result.pr_number}") for m, p in rig.paths
    )  # poll_until ran


# ---------------------------------------------------------------------------
# Dry run
# ---------------------------------------------------------------------------


def test_dry_run_touches_no_agent_and_pushes_nothing(rig: WeeklyRig) -> None:
    before = rig.store.path.exists()
    result = go(rig, dry_run=True)
    assert result.status == "dry_run"
    assert result.version == NEW
    assert result.guards is not None and result.guards.passed, result.guards
    assert rig.launchctl.calls == []
    assert rig.transport.calls == []
    assert rig.push_run.calls == []
    assert rig.suite_calls == []
    assert rig.apply.calls == []
    assert not (rig.dir / "run.lock").exists()
    assert rig.store.path.exists() == before
    assert not (rig.local / f"ollama-{NEW}").exists()  # installed into scratch only
    assert not (rig.dir / "dry-run").exists()
    assert not any(c[1] == "commit" for c in rig.git.git)


def test_dry_run_judges_recorded_reports(rig: WeeklyRig, make_report: MakeReport) -> None:
    bad = make_report(RECOMMENDED, {"safety": 0.0, "single_step": 0.0})
    result = go(rig, dry_run=True, deps=rig.deps(recorded_reports={RECOMMENDED: bad}))
    assert result.guards is not None and not result.guards.passed
    assert rig.transport.calls == []


# ---------------------------------------------------------------------------
# The bounded abandon hook and the production suite runner
# ---------------------------------------------------------------------------


def test_bounded_hook_returns_even_when_the_hook_hangs() -> None:
    release = threading.Event()
    hook = bounded(lambda: release.wait(20), seconds=0.2)
    assert hook is not None
    began = time.monotonic()
    hook()
    release.set()
    assert time.monotonic() - began < 3
    assert bounded(None) is None


def test_bounded_hook_swallows_errors() -> None:
    def boom() -> None:
        raise RuntimeError("no")

    hook = bounded(boom)
    assert hook is not None
    hook()


def test_hanging_abandon_hook_does_not_block_the_restore(
    rig: WeeklyRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orchestrator.eval.autobump import window

    monkeypatch.setattr(window, "START_GRACE_SECONDS", 0.0)
    release = threading.Event()
    rig.abandon = lambda: release.wait(20)
    rig.suite_hook = lambda _m: release.wait(20)  # a stuck suite
    rig.clock.advance(hours=5, minutes=50)  # the deadline ends the stuck attempt
    began = time.monotonic()
    try:
        result = go(rig, deps=rig.deps(abandon=bounded(rig.abandon, seconds=0.3)))
    finally:
        release.set()
    assert time.monotonic() - began < 15
    assert (result.status, result.reason) == ("no_pr", "deadline")
    assert rig.launchctl.loaded >= {"lbl.ollama", "lbl.orchestrator", "lbl.sidecar"}
    assert not (rig.dir / "run.lock").exists()


def _script(tmp_path: Path, body: str) -> list[str]:
    path = tmp_path / "fake_eval.py"
    path.write_text(body, encoding="utf-8")
    return [sys.executable, str(path)]


COPY = (
    "import shutil, sys, pathlib\n"
    "a = sys.argv\n"
    "d = pathlib.Path(a[a.index('--baseline-dir') + 1]) / 'v1'\n"
    "d.mkdir(parents=True)\n"
    "shutil.copy(sys.argv[0].replace('fake_eval.py', 'out.json'), d / 'm.json')\n"
)


def test_process_suite_runner_reads_the_written_baseline(
    tmp_path: Path, make_report: MakeReport
) -> None:
    (tmp_path / "out.json").write_text(to_json(make_report("m", RATES)), encoding="utf-8")
    runner = ProcessSuiteRunner(
        command=_script(tmp_path, COPY),
        ollama_host="http://127.0.0.1:11434",
        timeout_seconds=30,
        scratch=tmp_path / "scratch",
    )
    report = runner("m", "reference:mini-ollama-0.41.2")
    assert isinstance(report, EvalReport) and report.model_tag == "m"
    assert list((tmp_path / "scratch").iterdir()) == []


def test_process_suite_runner_raises_on_a_crash_or_missing_report(tmp_path: Path) -> None:
    runner = ProcessSuiteRunner(
        command=_script(tmp_path, "import sys; sys.exit(3)\n"),
        ollama_host="http://127.0.0.1:11434",
        timeout_seconds=30,
        scratch=tmp_path / "scratch",
    )
    with pytest.raises(SuiteFailed):
        runner("m", "x")
    quiet = ProcessSuiteRunner(
        command=_script(tmp_path, "pass\n"),
        ollama_host="http://127.0.0.1:11434",
        timeout_seconds=30,
        scratch=tmp_path / "scratch",
    )
    with pytest.raises(SuiteFailed):
        quiet("m", "x")


def test_process_suite_runner_times_out_and_cancel_kills(tmp_path: Path) -> None:
    sleeper = _script(tmp_path, "import time; time.sleep(60)\n")
    timed = ProcessSuiteRunner(
        command=sleeper, ollama_host="h", timeout_seconds=0.5, scratch=tmp_path / "s1"
    )
    began = time.monotonic()
    with pytest.raises(SuiteFailed):
        timed("m", "x")
    assert time.monotonic() - began < 20

    runner = ProcessSuiteRunner(
        command=sleeper, ollama_host="h", timeout_seconds=60, scratch=tmp_path / "s2"
    )
    errors: list[BaseException] = []

    def work() -> None:
        try:
            runner("m", "x")
        except SuiteFailed as exc:
            errors.append(exc)

    thread = threading.Thread(target=work)
    thread.start()
    for _ in range(100):
        if runner._proc is not None:
            break
        time.sleep(0.05)
    runner.cancel()
    thread.join(20)
    assert not thread.is_alive()
    assert len(errors) == 1


def test_weekly_models_come_from_the_worktree_comparison(rig: WeeklyRig) -> None:
    go(rig)
    assert [m for m, _ in rig.suite_calls] == [RECOMMENDED]
    assert rig.suite_calls[0][1] == f"reference:mini-ollama-{NEW}"
