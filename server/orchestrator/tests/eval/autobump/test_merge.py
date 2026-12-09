# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Tests for the autobump merge gate (#53). No network: a recorded-response shim stands in."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from orchestrator.eval.autobump import merge as merge_mod
from orchestrator.eval.autobump.config import Config
from orchestrator.eval.autobump.github import AuthError, GitHub, GitHubError
from orchestrator.eval.autobump.merge import (
    MergeOutcome,
    content_hash,
    poll_until,
    required_checks_green,
    try_merge,
)
from orchestrator.eval.autobump.state import PendingMerge, State
from orchestrator.eval.autobump.token import Secret

from .fakes import FakeClock
from .test_pr import REPO, TOKEN_VALUE, RecordingTransport

SHA = "a" * 40
OTHER = "b" * 40
FILES = {"CLAUDE.md": b"fixture-one\n", "deploy/x": b"fixture-two"}
GOOD_HASH = content_hash(FILES)
CFG = Config(
    enabled=True,
    auto_merge=True,
    shadow_runs_required=3,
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
GATE = "CI gate"
MD = "CLAUDE.md updated"


class World:
    """A scripted repository: one PR, its runs and jobs. Records every merge request."""

    def __init__(self) -> None:
        self.pr: dict[str, Any] = {
            "state": "open",
            "mergeable_state": "clean",
            "head": {"sha": SHA},
        }
        self.jobs: list[tuple[str, str | None]] = [(GATE, "success"), (MD, "success")]
        self.runs: list[dict[str, Any]] = [{"id": 11, "head_sha": SHA}]
        self.merge_status = 200
        self.heads: list[str] = []  # successive head SHAs returned by PR reads
        self.merges: list[dict[str, Any]] = []
        self.transport = RecordingTransport(self.handle)
        self.gh = GitHub(self.transport, Secret(TOKEN_VALUE))

    @staticmethod
    def page(items: list[Any], path: str) -> list[Any]:
        query = dict(p.split("=") for p in path.split("?")[1].split("&"))
        size, number = int(query["per_page"]), int(query.get("page", "1"))
        return items[(number - 1) * size : number * size]

    def handle(self, method: str, path: str, body: dict[str, Any] | None) -> tuple[int, Any]:
        if method == "PUT" and path.endswith("/merge"):
            assert body is not None
            self.merges.append(body)
            return self.merge_status, {"merged": self.merge_status == 200}
        if path.startswith(f"{REPO}/pulls/7"):
            if self.heads:
                self.pr["head"] = {"sha": self.heads.pop(0)}
            return 200, self.pr
        if path.startswith(f"{REPO}/actions/runs?"):
            return 200, {"workflow_runs": self.page(self.runs, path)}
        if path.startswith(f"{REPO}/actions/runs/11/jobs"):
            jobs = [{"name": n, "conclusion": c} for n, c in self.jobs]
            return 200, {"jobs": self.page(jobs, path)}
        return 200, {}


def state_with(shadow: int = 3, pending: bool = True, digest: str = GOOD_HASH) -> State:
    state = State(shadow_completed=shadow)
    if pending:
        state.pending_merge[7] = PendingMerge("{}", digest)
    return state


def run(world: World, *, cfg: Config = CFG, state: State | None = None, paused: bool = False):
    return try_merge(
        world.gh,
        pr=7,
        cfg=cfg,
        state=state or state_with(),
        paused=paused,
        allowlisted_files=lambda sha: dict(FILES),
    )


def test_happy_path_merges_once() -> None:
    world = World()
    assert run(world) is MergeOutcome.merged
    assert len(world.merges) == 1


@pytest.mark.parametrize(
    "case",
    [
        "auto_merge_false",
        "shadow_short",
        "paused",
        "no_pending",
        "pr_closed",
        "hash_changed",
        "not_clean",
        "gate_skipped",
        "gate_missing",
        "md_missing",
        "md_cancelled",
        "gate_in_progress",
    ],
)
def test_merge_only_when_every_condition_holds(case: str) -> None:
    world = World()
    cfg, state, paused = CFG, state_with(), False
    if case == "auto_merge_false":
        cfg = replace(CFG, auto_merge=False)
    elif case == "shadow_short":
        state = state_with(shadow=2)
    elif case == "paused":
        paused = True
    elif case == "no_pending":
        state = state_with(pending=False)
    elif case == "pr_closed":
        world.pr["state"] = "closed"
    elif case == "hash_changed":
        state = state_with(digest="0" * 64)
    elif case == "not_clean":
        world.pr["mergeable_state"] = "blocked"
    elif case == "gate_skipped":
        world.jobs = [(GATE, "skipped"), (MD, "success")]
    elif case == "gate_missing":
        world.jobs = [(MD, "success")]
    elif case == "md_missing":
        world.jobs = [(GATE, "success")]
    elif case == "md_cancelled":
        world.jobs = [(GATE, "success"), (MD, "cancelled")]
    elif case == "gate_in_progress":
        world.jobs = [(GATE, None), (MD, "success")]
    outcome = run(world, cfg=cfg, state=state, paused=paused)
    waits = {"not_clean", "gate_skipped", "gate_missing", "md_missing", "md_cancelled"}
    waits.add("gate_in_progress")
    assert outcome is (MergeOutcome.not_ready if case in waits else MergeOutcome.blocked)
    assert world.merges == []


def test_commit_pushed_after_guards_blocks_merge() -> None:
    world = World()
    changed = dict(FILES, **{"deploy/x": b"fixture-two plus an extra commit"})
    outcome = try_merge(
        world.gh,
        pr=7,
        cfg=CFG,
        state=state_with(),
        paused=False,
        allowlisted_files=lambda sha: changed,
    )
    assert outcome is MergeOutcome.blocked
    assert world.merges == []


def test_head_moved_after_check_reevaluates() -> None:
    world = World()
    world.heads = [SHA, OTHER]  # first read verifies SHA, the re-read before merging moved
    assert run(world) is MergeOutcome.reevaluate
    assert world.merges == []


def test_merge_conflict_from_api_reevaluates() -> None:
    world = World()
    world.merge_status = 409
    assert run(world) is MergeOutcome.reevaluate
    assert len(world.merges) == 1


def test_other_merge_refusal_is_not_ready_and_auth_error_propagates() -> None:
    world = World()
    world.merge_status = 405
    assert run(world) is MergeOutcome.not_ready

    world2 = World()
    world2.transport.handler = lambda m, p, b: (401, {})
    with pytest.raises(AuthError):
        run(world2)


def test_merge_request_carries_sha_and_merge_method_only() -> None:
    world = World()
    run(world)
    assert world.merges == [{"sha": SHA, "merge_method": "merge"}]
    puts = [(m, p) for m, p in world.transport.paths if m == "PUT"]
    assert puts == [("PUT", f"{REPO}/pulls/7/merge")]
    assert not any(m == "DELETE" for m, _ in world.transport.paths)


def test_required_checks_read_job_conclusions_by_exact_name() -> None:
    world = World()
    world.jobs = [(GATE, "success"), ("CI gate (extra)", "success"), (MD, "failure")]
    assert required_checks_green(world.gh, SHA) is False
    world.jobs = [(GATE, "success"), (MD, "success")]
    assert required_checks_green(world.gh, SHA) is True


def test_content_hash_is_deterministic_and_not_concatenation_collidable() -> None:
    assert content_hash({"a": b"x", "b": b"y"}) == content_hash({"b": b"y", "a": b"x"})
    assert content_hash({"a": b"xy", "b": b""}) != content_hash({"a": b"x", "b": b"y"})
    assert content_hash({"a": b"x", "b": b"y"}) != content_hash({"b": b"x", "a": b"y"})
    assert content_hash({"ab": b"c"}) != content_hash({"a": b"bc"})


def test_polling_stops_at_90_minutes() -> None:
    world = World()
    world.pr["mergeable_state"] = "blocked"  # never becomes ready
    clock = FakeClock()
    start = clock.now()
    outcome = poll_until(
        world.gh,
        pr=7,
        cfg=CFG,
        state=state_with(),
        paused=lambda: False,
        allowlisted_files=lambda sha: dict(FILES),
        clock=clock,
    )
    assert outcome is MergeOutcome.not_ready
    assert (clock.now() - start).total_seconds() == 90 * 60
    assert world.merges == []
    reads = [p for m, p in world.transport.paths if p == f"{REPO}/pulls/7"]
    assert len(reads) == 46  # every 2 minutes, at 0 and at 90


def test_polling_merges_when_ready_and_stops_on_blocked() -> None:
    world = World()
    world.pr["mergeable_state"] = "blocked"
    clock = FakeClock()
    calls = {"n": 0}

    def flip(sha: str) -> dict[str, bytes]:
        calls["n"] += 1
        if calls["n"] == 3:
            world.pr["mergeable_state"] = "clean"
        return dict(FILES)

    outcome = poll_until(
        world.gh,
        pr=7,
        cfg=CFG,
        state=state_with(),
        paused=lambda: False,
        allowlisted_files=flip,
        clock=clock,
    )
    assert outcome is MergeOutcome.merged
    assert len(world.merges) == 1

    world2 = World()
    outcome = poll_until(
        world2.gh,
        pr=7,
        cfg=CFG,
        state=state_with(),
        paused=lambda: True,
        allowlisted_files=lambda sha: dict(FILES),
        clock=FakeClock(),
    )
    assert outcome is MergeOutcome.blocked
    assert world2.transport.calls == []


def test_jobs_on_a_later_page_are_found(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(merge_mod, "PER_PAGE", 2)
    world = World()
    world.jobs = [("a", "success"), ("b", "success"), (GATE, "success"), (MD, "success")]
    assert required_checks_green(world.gh, SHA) is True


def test_runs_on_a_later_page_are_found(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(merge_mod, "PER_PAGE", 1)
    world = World()
    world.runs = [{"id": 5, "head_sha": SHA}, {"id": 11, "head_sha": SHA}]
    assert required_checks_green(world.gh, SHA) is True


def test_truncated_job_list_is_not_green(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(merge_mod, "PER_PAGE", 1)
    monkeypatch.setattr(merge_mod, "MAX_PAGES", 2)
    world = World()
    world.jobs = [("a", "success"), ("b", "success"), (GATE, "success"), (MD, "success")]
    assert required_checks_green(world.gh, SHA) is False


def test_truncated_run_list_is_not_green(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(merge_mod, "PER_PAGE", 1)
    monkeypatch.setattr(merge_mod, "MAX_PAGES", 1)
    world = World()
    world.runs = [{"id": 5, "head_sha": SHA}, {"id": 11, "head_sha": SHA}]
    assert required_checks_green(world.gh, SHA) is False


def test_each_runs_jobs_are_fetched_once_for_both_checks() -> None:
    world = World()
    world.jobs = [(GATE, "success"), (MD, "success")]
    world.runs = [{"id": 11, "head_sha": SHA}]
    assert required_checks_green(world.gh, SHA) is True
    job_reads = [p for m, p in world.transport.paths if "/runs/11/jobs" in p]
    assert len(job_reads) == 1


def test_request_budget_bounds_one_evaluation(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World()
    # Many newer runs without the required jobs force one jobs request per run.
    world.runs = [{"id": 100 + i, "head_sha": SHA} for i in range(40)] + [
        {"id": 11, "head_sha": SHA}
    ]
    monkeypatch.setattr(merge_mod, "PER_PAGE", 100)
    monkeypatch.setattr(merge_mod, "MAX_PAGES", 5)
    assert required_checks_green(world.gh, SHA) is False
    assert len(world.transport.calls) <= merge_mod.MAX_REQUESTS + 1  # +1 for the expiry probe


@pytest.mark.parametrize("key", ["workflow_runs", "jobs"])
@pytest.mark.parametrize("bad", ["text", 5, {"a": 1}, None])
def test_non_list_under_a_listing_key_is_not_green(key: str, bad: Any) -> None:
    world = World()
    base = world.handle

    def handler(method: str, path: str, body: dict[str, Any] | None) -> tuple[int, Any]:
        status, payload = base(method, path, body)
        if isinstance(payload, dict) and key in payload:
            payload = {key: bad}
        return status, payload

    world.transport.handler = handler
    assert required_checks_green(world.gh, SHA) is False


def test_github_error_carries_the_status_and_no_body() -> None:
    world = World()
    world.transport.handler = lambda m, p, b: (409, {"message": "secret body text"})
    with pytest.raises(GitHubError) as err:
        world.gh.get(f"{REPO}/pulls/7")
    assert err.value.status == 409
    assert "secret body text" not in str(err.value)
    assert GitHubError("no response").status is None


def test_merge_conflict_uses_the_typed_status_not_the_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World()
    world.merge_status = 409
    original = GitHubError.__str__
    monkeypatch.setattr(GitHubError, "__str__", lambda self: "opaque")
    try:
        assert run(world) is MergeOutcome.reevaluate
    finally:
        monkeypatch.setattr(GitHubError, "__str__", original)


def test_github_error_is_not_swallowed_on_pr_read() -> None:
    world = World()
    world.transport.handler = lambda m, p, b: (500, {})
    with pytest.raises(GitHubError):
        run(world)
    assert world.merges == []
