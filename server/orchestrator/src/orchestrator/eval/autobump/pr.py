# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Open, label and supersede the autobump pull request (#53).

All public text comes from `pr_text`. Nothing here merges a pull request or turns on
auto-merge; the merge gate is a separate step (Task 21).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass

from orchestrator.eval.autobump.github import REPO_PREFIX, GitHub, GitHubError
from orchestrator.eval.autobump.guards import GuardResult
from orchestrator.eval.autobump.pr_text import (
    REVIEW_LABEL,
    render_commit_message,
    render_superseded_comment,
    render_tripped_comment,
)
from orchestrator.eval.autobump.state import PendingMerge, State

VERSION_LABEL = "version:patch"
PASSED_LABEL = "autobump:guards-passed"
BASE = "main"
OUTCOME_PASSED = "pr_guards_passed"
OUTCOME_TRIPPED = "pr_needs_review"
CREATED_KEY = "created_prs"
_PR_OUTCOMES = frozenset({OUTCOME_PASSED, OUTCOME_TRIPPED})
_VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_BRANCH = re.compile(r"^autobump/ollama-(\d+)\.(\d+)\.(\d+)$")
_REPO_FULL = "hey-sotto/sotto"


@dataclass(frozen=True)
class PrResult:
    """The outcome of `open_pr`.

    Arguments:
        opened: True when a pull request was created.
        skipped: True when the version already had a pull request and nothing was sent.
        number: The pull request number, when opened.
        url: The pull request page, when opened.
        pending_merge: True when a pending-merge entry was recorded.
    """

    opened: bool
    skipped: bool = False
    number: int | None = None
    url: str | None = None
    pending_merge: bool = False


def branch_name(version: str) -> str:
    """The branch for a candidate version.

    Arguments:
        version: `X.Y.Z`.

    Returns:
        `autobump/ollama-X.Y.Z`.

    Raises:
        ValueError: The version is not `X.Y.Z`.
    """
    if not _VERSION.fullmatch(version):
        raise ValueError("version must look like X.Y.Z")
    return f"autobump/ollama-{version}"


def already_attempted(state: State, version: str) -> bool:
    """Whether the state records any attempt for this version.

    Arguments:
        state: The autobump state.
        version: The candidate version.

    Returns:
        True when `state.attempted` has the version.
    """
    return version in state.attempted


def _finished(state: State, version: str) -> None:
    """Forget the created-pull-request record once every step for it is done."""
    orphans = state.extra.get(CREATED_KEY, {})
    orphans.pop(version, None)
    if not orphans:
        state.extra.pop(CREATED_KEY, None)


def _resume(gh: GitHub, number: int) -> tuple[int, str | None] | None:
    """Return `(number, html_url)` when the recorded pull request is still open, else None."""
    try:
        item = gh.get(f"{REPO_PREFIX}pulls/{number}").body
    except GitHubError as exc:
        if exc.status == 404:
            return None
        raise
    if not isinstance(item, dict) or item.get("state") != "open":
        return None
    return number, item.get("html_url")


def _guards_json(guards: GuardResult) -> str:
    """Serialize the typed guard outcome for the pending-merge entry."""
    return json.dumps(asdict(guards), sort_keys=True)


def open_pr(
    gh: GitHub,
    *,
    version: str,
    body: str,
    guards: GuardResult,
    content_hash: str,
    state: State,
    base_sha: str | None = None,
    on_created: Callable[[int], None] | None = None,
) -> PrResult:
    """Open the pull request against `main` and label it.

    A full pass gets `version:patch`, then `autobump:guards-passed` and a pending-merge entry
    (written only after both labels are on). A trip gets `version:patch`, then
    `autobump:needs-review` and the tripped-guards comment, and no pending-merge entry. The
    caller saves `state`.

    Arguments:
        gh: The GitHub client.
        version: The candidate engine version (`X.Y.Z`); the branch must already be pushed.
        body: The pull request body, from `pr_text.render_pr_body`.
        guards: The guard outcome.
        content_hash: Hash of the allowlisted files the guards judged.
        state: The autobump state; updated in memory.
        base_sha: The tip of `main` the branch was cut from (the fork point). Recorded in the
            pending-merge entry so `tend` can tell whether `main` changed a measured path since.
            A missing value makes `tend` send the pull request to review when it falls behind.
        on_created: Called with the pull request number right after it was created and recorded
            in `state.extra["created_prs"]`, before the label and comment steps, so the caller can
            save the state. If a later step fails, a retry of the same version resumes this pull
            request (it never creates a second one) and the record is dropped once it finishes.

    Returns:
        The result. `skipped` is set, and nothing is sent, when this module already opened a
        pull request for the version.

    Raises:
        ValueError: The version is not `X.Y.Z` (checked before any call).
        GitHubError: A call failed.
    """
    branch = branch_name(version)
    if state.attempted.get(version) in _PR_OUTCOMES:
        return PrResult(opened=False, skipped=True)
    orphans: dict[str, int] = state.extra.get(CREATED_KEY, {})
    url = None
    number = 0
    if version in orphans:  # an earlier run created the pull request and stopped before labeling
        found = _resume(gh, int(orphans[version]))
        if found is None:  # closed or gone meanwhile: forget it and open a fresh one
            _finished(state, version)
        else:
            number, url = found
    if not number:
        title = render_commit_message(version, []).splitlines()[0]
        created = gh.post(
            f"{REPO_PREFIX}pulls", {"title": title, "head": branch, "base": BASE, "body": body}
        ).body
        number = int(created["number"])
        url = created.get("html_url")
        state.extra.setdefault(CREATED_KEY, {})[version] = number
        if on_created is not None:
            on_created(number)
    issue = f"{REPO_PREFIX}issues/{number}"
    gh.post(f"{issue}/labels", {"labels": [VERSION_LABEL]})
    if guards.passed:
        gh.post(f"{issue}/labels", {"labels": [PASSED_LABEL]})
        state.pending_merge[number] = PendingMerge(_guards_json(guards), content_hash, base_sha)
        state.attempted[version] = OUTCOME_PASSED
        _finished(state, version)
        return PrResult(True, number=number, url=url, pending_merge=True)
    gh.post(f"{issue}/labels", {"labels": [REVIEW_LABEL]})
    gh.post(f"{issue}/comments", {"body": render_tripped_comment(guards)})
    state.attempted[version] = OUTCOME_TRIPPED
    _finished(state, version)
    return PrResult(True, number=number, url=url)


def supersede(gh: GitHub, state: State, new_version: str) -> list[int]:
    """Close open autobump pull requests for an older version, each with a comment.

    Only pull requests from a branch in this repository named `autobump/ollama-X.Y.Z` with a
    version below `new_version` are closed. Their pending-merge entries are dropped.

    Arguments:
        gh: The GitHub client.
        state: The autobump state; updated in memory.
        new_version: The new candidate version (`X.Y.Z`).

    Returns:
        The numbers of the closed pull requests.

    Raises:
        ValueError: The version is not `X.Y.Z`.
        GitHubError: A call failed.
    """
    match = _VERSION.fullmatch(new_version)
    if not match:
        raise ValueError("version must look like X.Y.Z")
    newest = tuple(int(p) for p in match.groups())
    listing = gh.get(f"{REPO_PREFIX}pulls?state=open&base={BASE}&per_page=100").body or []
    closed: list[int] = []
    for old in list(state.extra.get(CREATED_KEY, {})):  # an orphan of an older version is moot
        older = _VERSION.fullmatch(old)
        if older and tuple(int(p) for p in older.groups()) < newest:
            _finished(state, old)
    for item in listing:
        head = item.get("head") or {}
        found = _BRANCH.fullmatch(str(head.get("ref", "")))
        if not found or (head.get("repo") or {}).get("full_name") != _REPO_FULL:
            continue
        if tuple(int(p) for p in found.groups()) >= newest:
            continue
        number = int(item["number"])
        gh.post(f"{REPO_PREFIX}issues/{number}/comments", {"body": render_superseded_comment()})
        gh.patch(f"{REPO_PREFIX}pulls/{number}", {"state": "closed"})
        state.pending_merge.pop(number, None)
        closed.append(number)
    return closed
