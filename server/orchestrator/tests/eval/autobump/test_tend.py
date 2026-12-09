# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the autobump daily tend step (#53). A scripted repository stands in for GitHub."""

from __future__ import annotations

import base64
import json
import logging
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from orchestrator.eval.autobump import tend as tend_mod
from orchestrator.eval.autobump.config import Config
from orchestrator.eval.autobump.github import GitHub
from orchestrator.eval.autobump.guards import GuardResult
from orchestrator.eval.autobump.merge import content_hash
from orchestrator.eval.autobump.pr_text import REVIEW_LABEL
from orchestrator.eval.autobump.state import PendingMerge, State, set_paused
from orchestrator.eval.autobump.tend import tend
from orchestrator.eval.autobump.token import Secret

from .fakes_switch import make_cfg
from .shim import EXPIRY, REPO, TOKEN_VALUE, FakeRun, RecordingTransport
from .test_recover import CAND, Rig

SHA = "a" * 40
BASE = "b" * 40
MAIN_NEW = "c" * 40
FILES = {"server/orchestrator/eval/comparison/v1/comparison.json": b"one\n"}
GOOD_HASH = content_hash(FILES)
GATE = "CI gate"
MD = "CLAUDE.md updated"
PR = 7
CHANGED = "server/orchestrator/eval/comparison/v1/comparison.json"


def cfg(**kw: Any) -> Config:
    return replace(make_cfg(), auto_merge=True, **kw)


class World:
    """A scripted repository with one autobump PR. Records every non-GET request."""

    def __init__(self, rig: Rig) -> None:
        self.rig = rig
        self.mergeable_state = "clean"
        self.created_at = rig.clock.now() - timedelta(days=1)
        self.jobs: list[tuple[str, str | None]] = [(GATE, "success"), (MD, "success")]
        self.pr_files = [{"filename": CHANGED, "status": "modified"}]
        self.main_commits = [MAIN_NEW, BASE]
        self.commit_files: dict[str, list[str]] = {MAIN_NEW: ["docs/other.md"]}
        self.issues: list[dict[str, Any]] = []
        self.extra_prs: list[dict[str, Any]] = []
        self.expiry_header = EXPIRY["github-authentication-token-expiration"]
        self.fail_status: int | None = None
        self.fail_label = False
        self.oversize = False
        self.contents_override: Any = None
        self.page_one: list[dict[str, Any]] = []
        self.transport = RecordingTransport(self.handle)
        self.gh = GitHub(self.transport, Secret(TOKEN_VALUE), run=FakeRun(), repo_dir=Path("/w"))

    def pr_info(self) -> dict[str, Any]:
        return {
            "number": PR,
            "state": "open",
            "mergeable_state": self.mergeable_state,
            "created_at": self.created_at.isoformat(),
            "head": {
                "sha": SHA,
                "ref": "autobump/ollama-0.41.7",
                "repo": {"full_name": "hey-sotto/sotto"},
            },
            # GitHub reports the current tip of the base branch here, not the fork point.
            "base": {"sha": self.main_commits[0], "ref": "main"},
        }

    @staticmethod
    def page(items: list[Any], path: str) -> list[Any]:
        query = dict(p.split("=") for p in path.split("?")[1].split("&") if "=" in p)
        size, number = int(query.get("per_page", "100")), int(query.get("page", "1"))
        return items[(number - 1) * size : number * size]

    def handle(self, method: str, path: str, body: dict[str, Any] | None) -> tuple[int, Any]:
        if self.fail_status is not None:
            return self.fail_status, {}
        if method == "POST" and path.endswith("/labels") and self.fail_label:
            return 500, {}
        if method != "GET":
            return (202 if path.endswith("update-branch") else 200), {"number": 99}
        if path.startswith(f"{REPO}/issues?"):
            return 200, self.issues
        if path.startswith(f"{REPO}/pulls?"):
            other = {"number": 8, "head": {"ref": "feat/other", "repo": {"full_name": "x/y"}}}
            everything = [*self.page_one, self.pr_info(), other, *self.extra_prs]
            return 200, self.page(everything, path)
        if path == f"{REPO}/pulls/99":  # the pull request created by a resumed retry
            return 200, {"number": 99, "state": "open", "html_url": "u"}
        if path.startswith(f"{REPO}/pulls/{PR}/files"):
            return 200, self.page(self.pr_files, path)
        if path.startswith(f"{REPO}/pulls/{PR}"):
            return 200, self.pr_info()
        if path.startswith(f"{REPO}/commits?"):
            return 200, [{"sha": s} for s in self.main_commits]
        if path.startswith(f"{REPO}/commits/"):
            sha = path.split("?")[0].rsplit("/", 1)[1]
            return 200, {"files": [{"filename": f} for f in self.commit_files.get(sha, [])]}
        if path.startswith(f"{REPO}/contents/"):
            name = path.split("?")[0].removeprefix(f"{REPO}/contents/")
            if self.contents_override is not None:
                return 200, self.contents_override
            if self.oversize:
                return 200, {"encoding": "none", "content": "", "size": 5_000_000}
            data = FILES[name]
            return 200, {"encoding": "base64", "content": base64.b64encode(data).decode()}
        if path.startswith(f"{REPO}/actions/runs?"):
            return 200, {"workflow_runs": [{"id": 11, "head_sha": SHA}]}
        if path.startswith(f"{REPO}/actions/runs/11/jobs"):
            return 200, {"jobs": [{"name": n, "conclusion": c} for n, c in self.jobs]}
        return 200, {}

    def writes(self) -> list[tuple[str, str, dict[str, Any] | None]]:
        out = []
        for method, url, _, body in self.transport.calls:
            if method != "GET":
                out.append(
                    (
                        method,
                        url.removeprefix("https://api.github.com"),
                        json.loads(body or b"null"),
                    )
                )
        return out


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return Rig(tmp_path, monkeypatch)


@pytest.fixture
def world(rig: Rig) -> World:
    return World(rig)


def pending(rig: Rig, base_sha: str | None = BASE) -> None:
    entry = PendingMerge("{}", GOOD_HASH, base_sha)
    rig.store.save(State(shadow_completed=3, pending_merge={PR: entry}))


def run(rig: Rig, world: World, config: Config | None = None, **kw: Any):
    return tend(env=rig.env(), gh=world.gh, cfg=config or cfg(), **kw)


# --- merge and behind --------------------------------------------------------------------


def test_tend_merges_a_green_guarded_pr(rig: Rig, world: World) -> None:
    pending(rig)
    result = run(rig, world)
    merges = [w for w in world.writes() if w[1].endswith("/merge")]
    assert [m[2] for m in merges] == [{"sha": SHA, "merge_method": "merge"}]
    assert result.merged == [PR]
    assert PR not in rig.store.load().pending_merge


def test_tend_drops_pending_entry_when_main_touched_allowlisted_path(
    rig: Rig, world: World
) -> None:
    pending(rig)
    world.mergeable_state = "behind"
    world.commit_files[MAIN_NEW] = [CHANGED]
    result = run(rig, world)
    assert PR not in rig.store.load().pending_merge
    writes = world.writes()
    assert (
        "POST",
        f"{REPO}/issues/{PR}/labels",
        {"labels": [REVIEW_LABEL]},
    ) in writes
    assert any(w[1] == f"{REPO}/issues/{PR}/comments" for w in writes)
    assert not any(w[1].endswith("update-branch") for w in writes)
    assert result.needs_review == [PR]


def test_tend_updates_branch_when_main_did_not(rig: Rig, world: World) -> None:
    pending(rig)
    world.mergeable_state = "behind"
    result = run(rig, world)
    assert ("PUT", f"{REPO}/pulls/{PR}/update-branch", {"expected_head_sha": SHA}) in world.writes()
    assert PR in rig.store.load().pending_merge
    assert not any(w[1].endswith("/labels") for w in world.writes())
    assert result.updated == [PR]


def test_behind_fails_safe_when_base_not_found_in_main_history(rig: Rig, world: World) -> None:
    pending(rig)
    world.mergeable_state = "behind"
    world.main_commits = [MAIN_NEW]  # the recorded fork point never shows up
    run(rig, world)
    assert PR not in rig.store.load().pending_merge


def test_behind_without_a_recorded_fork_point_goes_to_review(rig: Rig, world: World) -> None:
    pending(rig, base_sha=None)
    world.mergeable_state = "behind"
    run(rig, world)
    assert PR not in rig.store.load().pending_merge
    assert not any(w[1].endswith("update-branch") for w in world.writes())


def test_needs_review_label_and_comment_post_once(rig: Rig, world: World) -> None:
    pending(rig)
    world.mergeable_state = "behind"
    world.commit_files[MAIN_NEW] = [CHANGED]
    run(rig, world)
    run(rig, world)
    again = [w for w in world.writes() if w[1].endswith(("/labels", "/comments"))]
    assert len(again) == 2


def test_label_failure_after_the_drop_is_retried(rig: Rig, world: World) -> None:
    pending(rig)
    world.mergeable_state = "behind"
    world.commit_files[MAIN_NEW] = [CHANGED]
    world.fail_label = True
    run(rig, world)
    assert PR in rig.store.load().pending_merge
    world.fail_label = False
    run(rig, world)
    assert PR not in rig.store.load().pending_merge
    assert any(w[1].endswith("/labels") for w in world.writes())


def test_oversize_file_never_matches_the_hash(rig: Rig, world: World) -> None:
    pending(rig)
    world.oversize = True
    run(rig, world)
    assert not any(w[1].endswith("/merge") for w in world.writes())


def test_listings_page_past_the_first_hundred(rig: Rig, world: World) -> None:
    pending(rig)
    filler = [
        {"number": 1000 + i, "head": {"ref": "feat/x", "repo": {"full_name": "x/y"}}}
        for i in range(100)
    ]
    world.page_one = filler  # the autobump PR is on page two
    run(rig, world)
    assert [m for m in world.writes() if m[1].endswith("/merge")]


def test_stale_prune_is_persisted_on_its_own(rig: Rig, world: World) -> None:
    rig.store.save(State(extra={"stale_commented": [PR, 999]}))
    run(rig, world)
    assert rig.store.load().extra["stale_commented"] == [PR]


def test_only_autobump_branches_are_touched(rig: Rig, world: World) -> None:
    pending(rig)
    run(rig, world)
    for _, path, _ in world.writes():
        assert "/8" not in path


# --- stale -------------------------------------------------------------------------------


def test_stale_pr_after_5_days_comments_once(rig: Rig, world: World) -> None:
    pending(rig)
    world.created_at = rig.clock.now() - timedelta(days=6)
    world.jobs = [(GATE, "failure"), (MD, "success")]
    world.mergeable_state = "unstable"
    first = run(rig, world)
    comments = [w for w in world.writes() if w[1] == f"{REPO}/issues/{PR}/comments"]
    assert len(comments) == 1
    assert first.stale == [PR]
    assert rig.notes.reasons == ["stale_pr"]
    run(rig, world)
    comments = [w for w in world.writes() if w[1] == f"{REPO}/issues/{PR}/comments"]
    assert len(comments) == 1
    assert rig.notes.reasons == ["stale_pr"]


def test_young_pr_with_failing_checks_is_left_alone(rig: Rig, world: World) -> None:
    pending(rig)
    world.jobs = [(GATE, "failure"), (MD, "success")]
    world.mergeable_state = "unstable"
    run(rig, world)
    assert world.writes() == []


# --- stand down --------------------------------------------------------------------------


def test_live_lock_makes_tend_stand_down(rig: Rig, world: World) -> None:
    rig.proc.table[7] = "t7"
    rig.write_lock(pid=7, start="t7")
    result = run(rig, world)
    assert result.status == "held"
    assert world.transport.calls == []


def test_paused_file_makes_tend_stand_down_and_log(
    rig: Rig, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    set_paused(rig.dir, "manual")
    with caplog.at_level(logging.INFO, logger=tend_mod.__name__):
        result = run(rig, world)
    assert result.status == "paused"
    assert world.transport.calls == []
    assert any("paused" in r.getMessage() for r in caplog.records)


def test_a_paused_tend_still_restores_a_crashed_window_first(rig: Rig, world: World) -> None:
    # recover runs before the paused check on purpose: tend is the daily net that revives the
    # brain even while paused, and recover never clears `paused`.
    set_paused(rig.dir, "manual")
    rig.write_lock(pid=7)  # a dead owner
    rig.stop_agents()
    rig.launchctl.loaded.add(CAND)
    result = run(rig, world)
    assert result.status == "paused"
    assert rig.store.load().agents_stopped is False
    assert not rig.lock_path.exists()
    assert CAND not in rig.launchctl.loaded
    assert (rig.dir / "paused").exists()
    assert world.transport.calls == []


def test_enabled_false_makes_tend_stand_down(rig: Rig, world: World) -> None:
    result = run(rig, world, config=replace(cfg(), enabled=False))
    assert result.status == "disabled"
    assert world.transport.calls == []


def test_failed_recovery_stands_down(
    rig: Rig, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tend_mod, "recover", lambda *, env: "failed")
    result = run(rig, world)
    assert result.status == "restore_failed"
    assert world.transport.calls == []


# --- token expiry ------------------------------------------------------------------------


def expiry_in(rig: Rig, world: World, days: int) -> date:
    due = rig.clock.now().date() + timedelta(days=days)
    world.transport.headers = {
        "github-authentication-token-expiration": f"{due.isoformat()} 00:00:00 UTC"
    }
    return due


def test_expiry_issue_opens_updates_and_closes(rig: Rig, world: World) -> None:
    due = expiry_in(rig, world, 10)
    run(rig, world)
    created = [w for w in world.writes() if w[0] == "POST" and w[1] == f"{REPO}/issues"]
    assert len(created) == 1
    assert created[0][2]["title"] == f"Engine autobump token expires on {due.isoformat()}"
    assert created[0][2]["labels"] == ["autobump"]
    assert due.isoformat() in created[0][2]["body"]

    world.issues = [
        {"number": 31, "title": f"Engine autobump token expires on {due.isoformat()}"},
        {"number": 32, "title": "something else", "pull_request": {}},
    ]
    world.transport.calls.clear()
    run(rig, world)
    assert [w[1] for w in world.writes()] == [f"{REPO}/issues/31/comments"]

    expiry_in(rig, world, 60)
    world.transport.calls.clear()
    run(rig, world)
    assert world.writes() == [("PATCH", f"{REPO}/issues/31", {"state": "closed"})]
    assert rig.store.load().token_expiry == rig.clock.now().date() + timedelta(days=60)


def test_expired_token_pauses_and_stops(rig: Rig, world: World) -> None:
    expiry_in(rig, world, 0)
    result = run(rig, world)
    assert result.status == "token_failure"
    assert (rig.dir / "paused").read_text().strip() == "token_failure"
    assert world.writes() == []


def test_missing_expiry_header_fails_closed(rig: Rig, world: World) -> None:
    world.transport.headers = {}
    result = run(rig, world)
    assert result.status == "token_failure"
    assert (rig.dir / "paused").exists()
    assert world.writes() == []


def test_401_pauses_and_makes_no_further_call(rig: Rig, world: World) -> None:
    world.fail_status = 401
    result = run(rig, world)
    assert result.status == "token_failure"
    assert (rig.dir / "paused").read_text().strip() == "token_failure"
    assert len(world.transport.calls) == 1


# --- unpushed result ---------------------------------------------------------------------


def test_unpushed_result_is_retried(rig: Rig, world: World) -> None:
    guards = GuardResult(passed=True, tripped=[], notices=[])
    from dataclasses import asdict

    rig.store.save(
        State(
            unpushed_result={
                "version": "0.41.9",
                "body": "body text",
                "guards": asdict(guards),
                "content_hash": "abc",
                "base_sha": BASE,
            }
        )
    )
    run(rig, world)
    pushes = world.gh._run.pushes  # type: ignore[union-attr]
    assert len(pushes) == 1
    assert pushes[0][0][-1] == "refs/heads/autobump/ollama-0.41.9:refs/heads/autobump/ollama-0.41.9"
    created = [w for w in world.writes() if w[1] == f"{REPO}/pulls"]
    assert len(created) == 1
    after = rig.store.load()
    assert after.unpushed_result is None
    assert after.attempted["0.41.9"] == "pr_guards_passed"
    assert after.pending_merge[99].base_sha == BASE


def test_unpushed_result_in_the_old_shape_retries_without_a_fork_point(
    rig: Rig, world: World
) -> None:
    rig.store.save(
        State(
            unpushed_result={
                "version": "0.41.9",
                "body": "b",
                "guards": {"passed": True, "tripped": [], "notices": []},
                "content_hash": "abc",
            }
        )
    )
    run(rig, world)
    after = rig.store.load()
    assert after.unpushed_result is None
    assert after.pending_merge[99].base_sha is None


def test_unpushed_result_stays_when_the_push_fails(rig: Rig, world: World) -> None:
    from orchestrator.eval.autobump.runner import RunResult

    world.gh._run.result = RunResult(1, "rejected")  # type: ignore[union-attr]
    rig.store.save(
        State(
            unpushed_result={
                "version": "0.41.9",
                "body": "b",
                "guards": {"passed": True, "tripped": [], "notices": []},
                "content_hash": "abc",
            }
        )
    )
    run(rig, world)
    assert rig.store.load().unpushed_result is not None
    assert not any(w[1] == f"{REPO}/pulls" for w in world.writes())


def flag_world(rig: Rig, world: World) -> None:
    pending(rig)
    world.mergeable_state = "behind"
    world.commit_files[MAIN_NEW] = [CHANGED]


def test_flagging_a_pr_notifies_once(rig: Rig, world: World) -> None:
    flag_world(rig, world)
    run(rig, world)
    run(rig, world)
    assert rig.notes.reasons == ["needs_review"]


def test_flagged_pr_is_escalated_after_the_stale_window_even_with_green_checks(
    rig: Rig, world: World
) -> None:
    flag_world(rig, world)
    world.created_at = rig.clock.now() - timedelta(days=6)
    run(rig, world)
    run(rig, world)
    assert rig.notes.reasons == ["needs_review", "stale_pr"]
    assert not any(
        w[1] == f"{REPO}/issues/{PR}/comments" and "5 days" in str(w[2]) for w in world.writes()
    )


def test_contents_response_that_is_not_an_object_never_matches(rig: Rig, world: World) -> None:
    pending(rig)
    world.contents_override = [{"name": "dir"}]
    run(rig, world)
    assert not any(w[1].endswith("/merge") for w in world.writes())


def test_non_list_markers_are_treated_as_empty(rig: Rig, world: World) -> None:
    rig.store.save(
        State(
            shadow_completed=3,
            pending_merge={PR: PendingMerge("{}", GOOD_HASH, BASE)},
            extra={"stale_commented": "oops", "review_labeled": 5, "review_commented": {}},
        )
    )
    world.mergeable_state = "behind"
    world.commit_files[MAIN_NEW] = [CHANGED]
    run(rig, world)
    assert PR not in rig.store.load().pending_merge
    assert rig.store.load().extra["review_labeled"] == [PR]


@pytest.mark.parametrize(("count", "complete"), [(300, True), (301, False)])
def test_exactly_three_full_pages_count_as_complete(
    rig: Rig, world: World, count: int, complete: bool
) -> None:
    world.pr_files = [{"filename": f"f{i}", "status": "modified"} for i in range(count)]
    paths = tend_mod.default_allowed_paths(world.gh)
    if complete:
        assert len(paths(PR)) >= count
    else:
        with pytest.raises(ValueError):
            paths(PR)


def test_a_pr_created_before_a_label_failure_is_resumed_not_duplicated(
    rig: Rig, world: World
) -> None:
    from dataclasses import asdict

    guards = GuardResult(passed=True, tripped=[], notices=[])
    rig.store.save(
        State(
            unpushed_result={
                "version": "0.41.9",
                "body": "body text",
                "guards": asdict(guards),
                "content_hash": "abc",
                "base_sha": BASE,
            }
        )
    )
    world.fail_label = True
    run(rig, world)
    mid = rig.store.load()
    assert mid.unpushed_result is not None
    assert mid.extra["created_prs"] == {"0.41.9": 99}  # saved before the label step failed
    world.fail_label = False
    run(rig, world)
    created = [w for w in world.writes() if w[1] == f"{REPO}/pulls"]
    assert len(created) == 1  # one pull request in total
    after = rig.store.load()
    assert after.unpushed_result is None
    assert after.attempted["0.41.9"] == "pr_guards_passed"
    assert "created_prs" not in after.extra
