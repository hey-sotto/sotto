# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The autobump merge gate (#53, spec section 8).

A pull request merges only when every condition holds at once: `auto_merge` is on and the shadow
runs are counted, there is no `paused` file, a pending-merge entry exists, the PR is open, the
allowlisted files at the head commit hash to what the guards judged, GitHub reports
`mergeable_state` clean, and the `CI gate` and `CLAUDE.md updated` jobs both concluded `success`
on that head commit. The merge is one request, pinned to the verified head SHA, using the
merge-commit method. This module has no admin, bypass or auto-merge option and never deletes the
branch. Nothing here talks to GitHub except through the existing `GitHub` client.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from enum import Enum
from typing import Any

from orchestrator.eval.autobump.config import Config
from orchestrator.eval.autobump.github import AuthError, GitHub, GitHubError
from orchestrator.eval.autobump.state import State

REPO = "/repos/hey-sotto/sotto"
REQUIRED_CHECKS = ("CI gate", "CLAUDE.md updated")
POLL_INTERVAL_SECONDS = 2 * 60
POLL_LIMIT_SECONDS = 90 * 60
_CONFLICT_RE = re.compile(r" returned 409$")


class MergeOutcome(Enum):
    """The result of one merge attempt.

    merged: The merge request succeeded.
    not_ready: Every fixed condition holds but GitHub or CI is not ready yet; try again later.
    reevaluate: The head moved (or GitHub refused the pinned SHA); start again from the top.
    blocked: A condition that waiting does not fix (switch off, paused, no entry, closed PR,
        changed content).
    """

    merged = "merged"
    not_ready = "not_ready"
    reevaluate = "reevaluate"
    blocked = "blocked"


def content_hash(paths: dict[str, bytes]) -> str:
    """Hash a set of files so that a change to any path or byte changes the digest.

    Each entry is the length-prefixed path followed by the length-prefixed bytes, in sorted path
    order, so moving bytes between files or joining two files cannot reproduce a digest.

    Arguments:
        paths: Repository path to file bytes.

    Returns:
        The hex sha256 digest.
    """
    digest = hashlib.sha256()
    for path in sorted(paths):
        name = path.encode()
        data = paths[path]
        digest.update(len(name).to_bytes(8, "big"))
        digest.update(name)
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return digest.hexdigest()


def _latest_conclusion(gh: GitHub, runs: list[dict[str, Any]], name: str) -> str | None:
    """The conclusion of the job called `name` in the newest run that has one, else None."""
    for run in sorted(runs, key=lambda r: int(r["id"]), reverse=True):
        jobs = gh.get(f"{REPO}/actions/runs/{int(run['id'])}/jobs?per_page=100").body or {}
        for job in jobs.get("jobs", []):
            if job.get("name") == name:
                return job.get("conclusion")
    return None


def required_checks_green(gh: GitHub, head_sha: str) -> bool:
    """Whether both required checks concluded `success` on the head commit.

    Arguments:
        gh: The GitHub client.
        head_sha: The head commit SHA.

    Returns:
        True only when the jobs named exactly `CI gate` and `CLAUDE.md updated` both have the
        conclusion `success`. A skipped, missing, neutral, cancelled or unfinished job is False.
    """
    body = gh.get(f"{REPO}/actions/runs?head_sha={head_sha}&per_page=100").body or {}
    runs = [r for r in body.get("workflow_runs", []) if r.get("head_sha", head_sha) == head_sha]
    return all(_latest_conclusion(gh, runs, name) == "success" for name in REQUIRED_CHECKS)


def _head(pr: dict[str, Any]) -> str:
    return str((pr.get("head") or {}).get("sha", ""))


def try_merge(
    gh: GitHub,
    *,
    pr: int,
    cfg: Config,
    state: State,
    paused: bool,
    allowlisted_files: Callable[[str], dict[str, bytes]],
) -> MergeOutcome:
    """Merge the pull request if and only if every condition of spec section 8 holds.

    Arguments:
        gh: The GitHub client.
        pr: The pull request number.
        cfg: The autobump config (`auto_merge`, `shadow_runs_required`).
        state: The state, which holds the shadow count and the pending-merge entry.
        paused: Whether the kill switch file exists.
        allowlisted_files: Returns the allowlisted files (path to bytes) as of a head SHA.

    Returns:
        `merged`, `not_ready`, `reevaluate` or `blocked`.

    Raises:
        AuthError: GitHub rejected the token.
        GitHubError: Any other failed read.
    """
    if not cfg.auto_merge or state.shadow_completed < cfg.shadow_runs_required or paused:
        return MergeOutcome.blocked
    entry = state.pending_merge.get(pr)
    if entry is None:
        return MergeOutcome.blocked
    info = gh.get(f"{REPO}/pulls/{pr}").body or {}
    sha = _head(info)
    if info.get("state") != "open" or not sha:
        return MergeOutcome.blocked
    if content_hash(allowlisted_files(sha)) != entry.content_hash:
        return MergeOutcome.blocked
    if info.get("mergeable_state") != "clean":
        return MergeOutcome.not_ready
    if not required_checks_green(gh, sha):
        return MergeOutcome.not_ready
    latest = gh.get(f"{REPO}/pulls/{pr}").body or {}
    if latest.get("state") != "open" or _head(latest) != sha:
        return MergeOutcome.reevaluate
    try:
        gh.put(f"{REPO}/pulls/{pr}/merge", {"sha": sha, "merge_method": "merge"})
    except AuthError:
        raise
    except GitHubError as exc:
        if _CONFLICT_RE.search(str(exc)):
            return MergeOutcome.reevaluate
        after = gh.get(f"{REPO}/pulls/{pr}").body or {}
        return MergeOutcome.reevaluate if _head(after) != sha else MergeOutcome.not_ready
    return MergeOutcome.merged


def poll_until(
    gh: GitHub,
    *,
    pr: int,
    cfg: Config,
    state: State,
    paused: Callable[[], bool],
    allowlisted_files: Callable[[str], dict[str, bytes]],
    clock: Any,
) -> MergeOutcome:
    """Try to merge every 2 minutes for up to 90 minutes.

    Stops at once on `merged` or `blocked`. `not_ready` and `reevaluate` wait and try again from
    the top. The clock is injected (`now()` and `sleep(seconds)`), so tests never wait.

    Arguments:
        gh: The GitHub client.
        pr: The pull request number.
        cfg: The autobump config.
        state: The state.
        paused: Called before each attempt; True when the kill switch file exists.
        allowlisted_files: Returns the allowlisted files as of a head SHA.
        clock: Provides `now()` and `sleep(seconds)`.

    Returns:
        The final outcome; `not_ready` when 90 minutes pass without a merge.
    """
    start = clock.now()
    outcome = MergeOutcome.not_ready
    while True:
        outcome = try_merge(
            gh,
            pr=pr,
            cfg=cfg,
            state=state,
            paused=paused(),
            allowlisted_files=allowlisted_files,
        )
        if outcome in (MergeOutcome.merged, MergeOutcome.blocked):
            return outcome
        elapsed = (clock.now() - start).total_seconds()
        if elapsed + POLL_INTERVAL_SECONDS > POLL_LIMIT_SECONDS:
            return MergeOutcome.not_ready if outcome is MergeOutcome.reevaluate else outcome
        clock.sleep(POLL_INTERVAL_SECONDS)
