# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Weekly pipeline tests (#53, spec sections 2 to 10). Everything outside is a fake."""

from __future__ import annotations

import logging
import threading
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from orchestrator.eval.autobump import lock, window
from orchestrator.eval.autobump import weekly as weekly_mod
from orchestrator.eval.autobump.apply import ApplyResult
from orchestrator.eval.autobump.config import Config
from orchestrator.eval.autobump.pinsites import COMPARISON_PATH
from orchestrator.eval.autobump.pr_text import REVIEW_LABEL
from orchestrator.eval.autobump.runner import RunResult
from orchestrator.eval.autobump.state import InstalledInfo, State, set_paused
from orchestrator.eval.autobump.weekly import (
    WeeklyDeps,
    WeeklyResult,
    run_weekly,
)

from .fakes_weekly import (
    BASE_SHA,
    NEW,
    PEAK,
    PIN,
    RECOMMENDED,
    FakeApply,
    MakeReport,
    WeeklyRig,
    make_cfg,
)
from .shim import TOKEN_VALUE, FakeRun


@pytest.fixture
def rig(tmp_path: Path, make_report: MakeReport, monkeypatch: pytest.MonkeyPatch) -> WeeklyRig:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    # The suite returns at once; the window waits for it with no real-time cutoff to race.
    monkeypatch.setattr(window, "START_GRACE_SECONDS", 120.0)
    return WeeklyRig(tmp_path, make_report)


def go(
    rig: WeeklyRig,
    *,
    cfg: Config | None = None,
    deps: WeeklyDeps | None = None,
    released: bool = True,
    dry_run: bool = False,
    force_version: str | None = None,
) -> WeeklyResult:
    """Run the pipeline; the run lock must be gone afterwards on every exit path."""
    result = run_weekly(
        env=rig.env(),
        gh=rig.gh(),
        cfg=cfg or make_cfg(),
        deps=deps or rig.deps(),
        dry_run=dry_run,
        force_version=force_version,
    )
    if released:
        assert not (rig.dir / "run.lock").exists()
    return result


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
    assert not any("commit" in c for c in rig.git.git)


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
    assert result.pr_number in rig.store.load().pending_merge  # recorded, never acted on


def test_pr_is_cut_from_origin_main_and_commits_neutrally(rig: WeeklyRig) -> None:
    go(rig)
    adds = [c for c in rig.git.git if c[1:3] == ["worktree", "add"]]
    assert adds and adds[0][3:5] == ["-B", f"autobump/ollama-{NEW}"] and adds[0][-1] == BASE_SHA
    commit_at = next(i for i, c in enumerate(rig.git.git) if "commit" in c[:7] and c[0] == "git")
    assert "--no-verify" in rig.git.git[commit_at]
    assert rig.git.git[commit_at][:5] == [
        "git",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "core.hooksPath=/dev/null",
    ]
    message = next(i for i in rig.git.inputs if i and i.startswith("chore(eval)"))
    assert f"pin the engine to Ollama {NEW}" in message
    assert "Co-Authored-By" not in message
    env = next(e for c, e in zip(rig.git.git, rig.git.envs, strict=True) if "commit" in c)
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
    def handler(method: str, path: str, body: dict[str, Any] | None) -> tuple[int, Any]:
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
    assert not rig.store.path.exists()
    assert not (rig.local / f"ollama-{NEW}").exists()  # installed into scratch only
    assert not (rig.dir / "dry-run").exists()
    assert not any("commit" in c for c in rig.git.git)


def test_dry_run_judges_recorded_reports(rig: WeeklyRig, make_report: MakeReport) -> None:
    bad = make_report(RECOMMENDED, {"safety": 0.0, "single_step": 0.0})
    result = go(rig, dry_run=True, deps=rig.deps(recorded_reports={RECOMMENDED: bad}))
    assert result.guards is not None and not result.guards.passed
    assert rig.transport.calls == []


# ---------------------------------------------------------------------------
# The bounded abandon hook and the production suite runner
# ---------------------------------------------------------------------------


def test_hanging_abandon_hook_does_not_block_the_restore(
    rig: WeeklyRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(window, "START_GRACE_SECONDS", 0.0)
    monkeypatch.setattr(weekly_mod, "ABANDON_BOUND_SECONDS", 0.3)
    release = threading.Event()
    rig.abandon = lambda: release.wait(20)  # a raw hook that hangs: weekly's own wrapper bounds it
    rig.suite_hook = lambda _m: release.wait(20)  # a stuck suite
    rig.clock.advance(hours=5, minutes=50)  # the deadline ends the stuck attempt
    began = time.monotonic()
    try:
        result = go(rig)
    finally:
        release.set()
    assert time.monotonic() - began < 10  # 20 s unbounded would fail this
    assert (result.status, result.reason) == ("no_pr", "deadline")
    assert rig.launchctl.loaded >= {"lbl.ollama", "lbl.orchestrator", "lbl.sidecar"}
    assert not (rig.dir / "run.lock").exists()


def test_weekly_models_come_from_the_worktree_comparison(rig: WeeklyRig) -> None:
    go(rig)
    assert [m for m, _ in rig.suite_calls] == [RECOMMENDED]
    assert rig.suite_calls[0][1] == f"reference:mini-ollama-{NEW}"


# ---------------------------------------------------------------------------
# Review fixes: lock, silent stops, signature, guard 4, force, tokens
# ---------------------------------------------------------------------------


def test_the_run_lock_is_held_through_the_window_and_acquired_once(
    rig: WeeklyRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    acquired: list[str] = []
    real = lock.acquire

    def spy(path: Path, **kwargs: Any) -> lock.LockHandle:
        acquired.append(kwargs["phase"])
        return real(path, **kwargs)

    monkeypatch.setattr(lock, "acquire", spy)
    seen: list[str | None] = []

    def peek(op: str, label: str) -> None:
        info = lock.read(rig.dir / "run.lock")
        seen.append(info.phase if info else None)

    rig.launchctl.on_call = peek
    assert go(rig).status == "pr_opened"
    assert acquired == ["discovering"]  # the window adopts the handle, nothing re-acquires
    assert seen and None not in seen  # held at every launchctl call
    assert {"window", "restoring"} >= set(seen)


def test_the_version_is_marked_in_progress_before_the_window_starts(rig: WeeklyRig) -> None:
    seen: list[str | None] = []
    rig.suite_hook = lambda _m: seen.append(rig.store.load().attempted.get(NEW))
    go(rig)
    assert seen == ["in_progress"]
    assert rig.store.load().attempted[NEW] == "pr_guards_passed"


def test_a_crashed_run_is_not_retried_blindly(rig: WeeklyRig) -> None:
    def boom(_m: str) -> None:
        raise SystemExit  # ends the attempt thread; the version stays in progress

    rig.suite_hook = boom
    go(rig)
    rig.suite_hook = None
    assert rig.store.load().attempted[NEW] != ""
    assert go(rig).status == "no_candidate"


def test_restart_failure_keeps_the_lock_pauses_and_posts_an_urgent_comment(
    tmp_path: Path, make_report: MakeReport
) -> None:
    rig = WeeklyRig(tmp_path, make_report)
    rig.launchctl.fail = {"start"}
    result = go(rig, released=False)
    assert (result.status, result.reason) == ("no_pr", "restart_failed")
    assert (rig.dir / "run.lock").exists()  # the window keeps it for recover; weekly never frees it
    assert (rig.dir / "paused").exists()
    assert "URGENT" in sent_text(rig)
    assert rig.store.load().attempted[NEW] == "restart_failed"
    assert rig.notes == ["restart_failed"]
    assert posts(rig, "/pulls") == []


def test_an_unexpected_window_error_after_a_failed_restore_keeps_the_lock(
    tmp_path: Path, make_report: MakeReport, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = WeeklyRig(tmp_path, make_report)
    rig.launchctl.fail = {"start"}
    real = weekly_mod.run_window

    def boom(**kwargs: Any) -> Any:
        real(**kwargs)  # the restore fails inside, then something else breaks
        raise RuntimeError("unexpected")

    monkeypatch.setattr(weekly_mod, "run_window", boom)
    with pytest.raises(RuntimeError):
        go(rig, released=False)
    assert (rig.dir / "run.lock").exists()


def test_wrong_candidate_version_is_an_engine_start_failure(rig: WeeklyRig) -> None:
    rig.ollama.candidate = "9.9.9"
    result = go(rig)
    assert (result.status, result.reason) == ("no_pr", "engine_start_failed")
    assert rig.suite_calls == []
    assert rig.store.load().attempted[NEW] == "engine_start_failed"
    assert rig.launchctl.loaded >= {"lbl.ollama", "lbl.orchestrator", "lbl.sidecar"}


def test_settings_mismatch_pauses_notifies_once_and_stops_nothing(
    tmp_path: Path, make_report: MakeReport
) -> None:
    rig = WeeklyRig(tmp_path, make_report)
    rig.git.reference_suite_version = "v0"
    result = go(rig)
    assert result.status == "settings_mismatch"
    assert rig.notes == ["settings_mismatch"]
    assert (rig.dir / "paused").read_text().strip() == "settings_mismatch"
    assert rig.launchctl.calls == []
    assert go(rig).status == "paused"  # not repeated every week
    assert rig.notes == ["settings_mismatch"]


def test_worktree_failure_notifies_and_marks_the_version(
    tmp_path: Path, make_report: MakeReport
) -> None:
    rig = WeeklyRig(tmp_path, make_report)
    rig.git.worktree_rc = 128
    result = go(rig)
    assert result.status == "worktree_failed"
    assert rig.notes == ["worktree_failed"]
    assert rig.store.load().attempted[NEW] == "worktree_failed"
    assert rig.launchctl.calls == []
    assert go(rig).status == "no_candidate"
    assert rig.notes == ["worktree_failed"]


def test_corrupt_state_pauses_and_notifies_once(rig: WeeklyRig) -> None:
    rig.store.path.write_text("{not json", encoding="utf-8")
    assert go(rig).status == "state_corrupt"
    assert rig.notes == ["state_corrupt"]
    assert (rig.dir / "paused").read_text().strip() == "state_corrupt"
    seen = len(rig.launchctl.calls)  # recover repairs a corrupt state by restoring the live set
    assert go(rig).status == "paused"
    assert rig.notes == ["state_corrupt"]
    assert len(rig.launchctl.calls) == seen
    assert posts(rig, "/pulls") == []


def test_a_lost_run_lock_stops_before_any_agent_and_notifies(rig: WeeklyRig) -> None:
    rig.git.on_fetch = lambda: (rig.dir / "run.lock").unlink()
    result = go(rig, released=False)
    assert result.status == "held"
    assert rig.notes == ["lock_lost"]
    assert rig.launchctl.calls == []
    assert rig.store.load().attempted.get(NEW) == "lock_lost"


def test_a_changed_signature_notes_and_notifies(rig: WeeklyRig) -> None:
    state = State()
    state.installed[PIN] = InstalledInfo(
        checksum_ok=True, extra={"signature_state": "developer-id", "team_id": "TEAM1"}
    )
    rig.store.save(state)
    result = go(rig)
    assert any("changed" in note for note in result.install_notes)
    assert "engine_signature_changed" in rig.notes
    recorded = rig.store.load().installed[NEW].extra
    assert recorded["signature_state"] == "unsigned"


def test_an_unchanged_signature_is_quiet(rig: WeeklyRig) -> None:
    state = State()
    state.installed[PIN] = InstalledInfo(checksum_ok=True, extra={"signature_state": "unsigned"})
    rig.store.save(state)
    result = go(rig)
    assert result.install_notes == []
    assert "engine_signature_changed" not in rig.notes


def test_a_build_failure_trips_guard_4_and_opens_a_review_pr(rig: WeeklyRig) -> None:
    rig.apply = FakeApply(
        ApplyResult(
            changed=[COMPARISON_PATH],
            rebuilt_recommended=None,
            build_error="comparison build failed: boom",
            verified=False,
            failure="comparison build failed: boom",
        )
    )
    result = go(rig)
    assert result.status == "pr_opened"
    assert result.guards is not None
    assert [(t.guard, t.code) for t in result.guards.tripped if t.guard == 4] == [
        (4, "build_error")
    ]
    assert REVIEW_LABEL in sent_text(rig)
    assert "boom" not in sent_text(rig)  # build output never reaches public text
    assert rig.store.load().attempted[NEW] == "pr_needs_review"


def test_a_build_failure_that_strays_outside_the_allowlist_opens_no_pr(rig: WeeklyRig) -> None:
    rig.apply = FakeApply(
        ApplyResult(
            changed=["server/orchestrator/src/orchestrator/main.py"],
            rebuilt_recommended=None,
            build_error="comparison build failed",
            verified=False,
            failure="comparison build failed",
        )
    )
    result = go(rig)
    assert (result.status, result.reason) == ("no_pr", "verification_failed")
    assert rig.push_run.pushes == []


def test_a_changed_recommendation_trips_guard_4_and_opens_a_review_pr(rig: WeeklyRig) -> None:
    rig.apply = FakeApply(
        ApplyResult(changed=[COMPARISON_PATH], rebuilt_recommended="other:tag", verified=True)
    )
    result = go(rig)
    assert result.status == "pr_opened"
    assert result.guards is not None
    assert any(t.guard == 4 and t.code == "recommendation_changed" for t in result.guards.tripped)
    assert rig.store.load().attempted[NEW] == "pr_needs_review"


def test_the_fork_point_reaches_the_pending_merge_entry(rig: WeeklyRig) -> None:
    result = go(rig)
    assert result.pr_number is not None
    entry = rig.store.load().pending_merge[result.pr_number]
    assert entry.base_sha == BASE_SHA
    assert entry.content_hash


def test_force_on_a_version_that_already_has_a_pr_changes_nothing(rig: WeeklyRig) -> None:
    state = State(attempted={NEW: "pr_guards_passed"})
    state.installed[NEW] = InstalledInfo(checksum_ok=True, evaluated=True, pr=7)
    rig.store.save(state)
    result = go(rig, force_version=NEW)
    assert result.status == "pr_skipped"
    assert rig.launchctl.calls == []
    assert rig.push_run.pushes == []
    after = rig.store.load()
    assert after.attempted == {NEW: "pr_guards_passed"}
    assert after.installed[NEW].pr == 7 and after.installed[NEW].evaluated
    assert after.unpushed_result is None


def test_the_expiry_is_recorded_in_state(rig: WeeklyRig) -> None:
    go(rig)
    assert rig.store.load().token_expiry == date(2027, 3, 1)


@pytest.mark.parametrize("header", ["2026-12-01 00:00:00 UTC", None])
def test_an_expired_or_missing_expiry_fails_closed_before_any_stop(
    rig: WeeklyRig, header: str | None
) -> None:
    rig.transport.headers = (
        {} if header is None else {"github-authentication-token-expiration": header}
    )
    assert go(rig).status == "token_failure"
    assert rig.launchctl.calls == []
    assert (rig.dir / "paused").exists()


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [
        ("no_candidate", ["weekly_clean"]),
        ("pr_opened", ["weekly_clean"]),
        ("no_pr", []),
        ("unpushed", []),
    ],
)
def test_the_attention_issue_is_resolved_only_after_a_clean_outcome(
    rig: WeeklyRig, scenario: str, expected: list[str]
) -> None:
    if scenario == "no_candidate":
        rig.release_list = []
    elif scenario == "no_pr":
        rig.fetch_error = OSError("x")
    elif scenario == "unpushed":
        rig.push_run = FakeRun(result=RunResult(1, "no"))
    go(rig)
    assert rig.resolved == expected


def test_a_failing_merge_poll_keeps_the_pr_result(rig: WeeklyRig) -> None:
    rig.store.save(State(shadow_completed=3))

    def handler(method: str, path: str, body: dict[str, Any] | None) -> tuple[int, Any]:
        if method == "POST" and path.endswith("/pulls"):
            return 201, {"number": 101, "html_url": "https://example.invalid/101"}
        if method == "GET" and path.endswith("/pulls/101"):
            return 500, {}
        return 200, [] if method == "GET" else {}

    rig.transport.handler = handler
    result = go(rig, cfg=make_cfg(auto_merge=True, shadow=3))
    assert (result.status, result.pr_number, result.merged) == ("pr_opened", 101, False)
    assert rig.resolved == ["weekly_clean"]


def test_dry_run_leaves_no_branch_in_the_clone(rig: WeeklyRig) -> None:
    go(rig, dry_run=True)
    assert any(c[1:3] == ["branch", "-D"] for c in rig.git.git)


def test_a_real_run_keeps_its_branch_for_the_unpushed_retry(rig: WeeklyRig) -> None:
    go(rig)
    assert not any(c[1:3] == ["branch", "-D"] for c in rig.git.git)


def test_the_token_stays_out_of_state_argv_and_logs(
    rig: WeeklyRig, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    go(rig)
    secret = TOKEN_VALUE
    assert secret not in rig.store.path.read_text()
    assert not any(secret in " ".join(c) for c in rig.git.calls)
    assert not any(secret in " ".join(c[0]) for c in rig.push_run.calls)
    assert secret not in caplog.text
    assert secret not in "".join(rig.notes)
    assert all(secret not in (i or "") for i in rig.git.inputs)
    assert all(secret not in str(e) for e in rig.git.envs)


REJECTED = "! [rejected]        autobump/ollama-0.41.2 -> autobump/ollama-0.41.2 (non-fast-forward)"


def test_a_rejected_push_is_typed_marked_and_not_called_unreachable(rig: WeeklyRig) -> None:
    rig.push_run = FakeRun(result=RunResult(1, REJECTED))
    result = go(rig)
    assert (result.status, result.reason) == ("no_pr", "push_rejected")
    state = rig.store.load()
    assert state.unpushed_result is None  # a retry would be rejected the same way
    assert state.attempted[NEW] == "push_rejected"
    text = sent_text(rig)
    assert "refused" in text and "unreachable" not in text
    assert posts(rig, "/pulls") == []
    assert go(rig).status == "no_candidate"  # not retried every week


def test_an_unreachable_remote_still_keeps_the_result_for_tend(rig: WeeklyRig) -> None:
    rig.push_run = FakeRun(result=RunResult(1, "fatal: unable to access: Could not resolve host"))
    result = go(rig)
    assert result.status == "unpushed"
    assert rig.store.load().unpushed_result is not None
    assert "unreachable" in sent_text(rig)


def test_a_pr_orphaned_mid_open_is_stored_with_its_number(rig: WeeklyRig) -> None:
    def handler(method: str, path: str, body: dict[str, Any] | None) -> tuple[int, Any]:
        if method == "POST" and path.endswith("/pulls"):
            return 201, {"number": 101, "html_url": "https://example.invalid/101"}
        if method == "POST" and path.endswith("/labels"):
            return 500, {}
        return 200, [] if method == "GET" else {}

    rig.transport.handler = handler
    assert go(rig).status == "unpushed"
    state = rig.store.load()
    assert state.unpushed_result is not None
    assert state.extra["created_prs"] == {NEW: 101}  # tend resumes this PR, never a second one
