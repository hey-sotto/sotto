# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The daily autobump `tend` step (#53, spec section 7 "The `tend` step").

Order, exactly: `enabled` off stands down first (no network). Then `recover`. Then a live lock
or the `paused` file stands down with a log line and no network call. Then the token expiry
action (open, update or close the reminder issue). A 401 or an unreadable expiry fails closed:
`paused` is written and nothing more is sent. Then a stored unpushed result is retried. Then
each open `autobump/ollama-X.Y.Z` pull request from this repository (no other pull request is
ever touched) is merged through `merge.try_merge`, or, when behind `main`, either marked for
review (when `main` changed a measured path since the base) or brought up to date through the
update-branch API. After 5 days with failing or pending checks it gets one comment and one
attention-issue request.

Nothing here merges except by calling `try_merge`. The token is never read or logged here.
"""

from __future__ import annotations

import base64
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from orchestrator.eval.autobump.apply import ALLOWED_PATHS
from orchestrator.eval.autobump.config import Config
from orchestrator.eval.autobump.env import AutobumpEnv
from orchestrator.eval.autobump.github import (
    BRANCH_RE,
    REPO_PREFIX,
    AuthError,
    GitHub,
    GitHubError,
)
from orchestrator.eval.autobump.guards import GuardResult, Tripped
from orchestrator.eval.autobump.merge import MergeOutcome, required_checks_green, try_merge
from orchestrator.eval.autobump.pr import branch_name, open_pr
from orchestrator.eval.autobump.pr_text import REVIEW_LABEL, render_reminder
from orchestrator.eval.autobump.recover import recover
from orchestrator.eval.autobump.state import State, StateCorruptError, paused
from orchestrator.eval.autobump.token import (
    FailClosed,
    TokenShapeError,
    expiry_action,
    fail_closed,
    fail_on_401,
    require_expiry,
    require_unexpired,
)

log = logging.getLogger(__name__)

STALE_AFTER = timedelta(days=5)
REMINDER_TITLE = "Engine autobump token expires on "
REMINDER_LABEL = "autobump"
STALE_REASON = "stale_pr"
STALE_KEY = "stale_commented"
MAX_COMMITS = 60
MAX_PAGES = 3
PER_PAGE = 100
# Fixed public text with no interpolation, so nothing from a log or a response can reach it.
# TODO(#53): move both into pr_text.py with the other templates (that module was frozen for
# this task by an in-flight review).
NEEDS_REVIEW_COMMENT = (
    "The main branch changed a file this pull request measured, so the measurements may no "
    "longer match. The pending merge is cancelled and a person needs to review this pull "
    "request.\n"
)
STALE_COMMENT = (
    "This pull request has been open for more than 5 days with failing or pending checks. It "
    "is listed in the attention issue.\n"
)

Status = Literal[
    "done",
    "disabled",
    "held",
    "paused",
    "restore_failed",
    "token_failure",
    "state_corrupt",
    "github_error",
]
FilesFn = Callable[[int, str], dict[str, bytes]]
PathsFn = Callable[[int], frozenset[str]]


@dataclass
class TendResult:
    """What one `tend` run did.

    Arguments:
        status: `done` when the run reached its end; otherwise why it stood down or stopped
            (`disabled`, `held`, `paused`, `restore_failed`, `token_failure`, `state_corrupt`,
            `github_error`).
        merged: Pull requests merged by this run.
        updated: Pull requests whose branch was updated from `main`.
        needs_review: Pull requests marked `autobump:needs-review` because `main` moved.
        stale: Pull requests commented and listed as stale by this run.
        retried: True when a stored unpushed result was pushed and its pull request opened.
    """

    status: Status
    merged: list[int] = field(default_factory=list)
    updated: list[int] = field(default_factory=list)
    needs_review: list[int] = field(default_factory=list)
    stale: list[int] = field(default_factory=list)
    retried: bool = False


def _pr_files(gh: GitHub, number: int) -> list[dict[str, Any]]:
    """List the files of a pull request, up to `MAX_PAGES` pages."""
    files: list[dict[str, Any]] = []
    for page in range(1, MAX_PAGES + 1):
        batch = gh.get(f"{REPO_PREFIX}pulls/{number}/files?per_page={PER_PAGE}&page={page}").body
        files += batch or []
        if len(batch or []) < PER_PAGE:
            break
    return files


def default_allowed_paths(gh: GitHub) -> PathsFn:
    """Allowlisted paths for the behind check: the PR's own files plus the generated outputs.

    Arguments:
        gh: The GitHub client.

    Returns:
        A function from a pull request number to the paths whose change on `main` makes the
        measurements stale.
    """

    def paths(number: int) -> frozenset[str]:
        own = {str(f["filename"]) for f in _pr_files(gh, number)}
        return frozenset(own) | ALLOWED_PATHS({}, ())

    return paths


def default_allowlisted_files(gh: GitHub) -> FilesFn:
    """Read the pull request's non-removed files at a head SHA through the contents API.

    Arguments:
        gh: The GitHub client.

    Returns:
        A function from (pull request number, head SHA) to path and bytes.
    """

    def files(number: int, sha: str) -> dict[str, bytes]:
        out: dict[str, bytes] = {}
        for item in _pr_files(gh, number):
            if item.get("status") == "removed":
                continue
            name = str(item["filename"])
            body = gh.get(f"{REPO_PREFIX}contents/{name}?ref={sha}").body or {}
            out[name] = base64.b64decode(body.get("content", ""))
        return out

    return files


def _main_touched(gh: GitHub, base_sha: str, allowed: frozenset[str]) -> bool:
    """Whether `main` changed an allowed path since `base_sha`. Unsure counts as yes."""
    newer: list[str] = []
    found = False
    for page in range(1, MAX_PAGES + 1):
        batch = gh.get(f"{REPO_PREFIX}commits?sha=main&per_page={PER_PAGE}&page={page}").body or []
        for commit in batch:
            if commit["sha"] == base_sha:
                found = True
                break
            newer.append(str(commit["sha"]))
        if found or len(batch) < PER_PAGE:
            break
    if not found or len(newer) > MAX_COMMITS:
        return True
    for sha in newer:
        detail = gh.get(f"{REPO_PREFIX}commits/{sha}").body or {}
        if any(f.get("filename") in allowed for f in detail.get("files", [])):
            return True
    return False


def _reminder(env: AutobumpEnv, gh: GitHub, state: State) -> None:
    """Open, update or close the token expiry reminder issue."""
    listing = gh.get(f"{REPO_PREFIX}issues?state=open&labels={REMINDER_LABEL}&per_page={PER_PAGE}")
    expiry = require_unexpired(env, require_expiry(env, listing.headers), env.clock.now().date())
    existing = next(
        (
            i
            for i in listing.body or []
            if "pull_request" not in i and str(i.get("title", "")).startswith(REMINDER_TITLE)
        ),
        None,
    )
    action = expiry_action(expiry, env.clock.now().date(), existing is not None)
    if action == "open":
        gh.post(
            f"{REPO_PREFIX}issues",
            {
                "title": f"{REMINDER_TITLE}{expiry.isoformat()}",
                "body": render_reminder(expiry),
                "labels": [REMINDER_LABEL],
            },
        )
    elif action == "update" and existing is not None:
        gh.post(
            f"{REPO_PREFIX}issues/{existing['number']}/comments", {"body": render_reminder(expiry)}
        )
    elif action == "close" and existing is not None:
        gh.patch(f"{REPO_PREFIX}issues/{existing['number']}", {"state": "closed"})
    state.token_expiry = expiry
    env.state.save(state)


def _retry_unpushed(env: AutobumpEnv, gh: GitHub, state: State) -> bool:
    """Push a stored unpushed result and open its pull request. Keeps it on any failure.

    The stored object has `version`, `body`, `guards` (the `GuardResult` fields) and
    `content_hash`.
    """
    stored = state.unpushed_result
    if stored is None:
        return False
    try:
        version = str(stored["version"])
        guards = GuardResult(
            passed=bool(stored["guards"]["passed"]),
            tripped=[Tripped(**t) for t in stored["guards"]["tripped"]],
            notices=list(stored["guards"]["notices"]),
        )
        branch = branch_name(version)
        if not gh.push_branch(branch).ok:
            log.warning("tend: the stored result could not be pushed; will retry")
            return False
        open_pr(
            gh,
            version=version,
            body=str(stored["body"]),
            guards=guards,
            content_hash=str(stored["content_hash"]),
            state=state,
        )
    except AuthError:
        raise
    except (GitHubError, KeyError, TypeError, ValueError):
        log.warning("tend: the stored result could not be retried; will retry")
        return False
    state.unpushed_result = None
    env.state.save(state)
    return True


def _is_stale(info: dict[str, Any], now: datetime) -> bool:
    created = datetime.fromisoformat(str(info["created_at"]).replace("Z", "+00:00"))
    return now - created > STALE_AFTER


def _tend_pr(
    env: AutobumpEnv,
    gh: GitHub,
    cfg: Config,
    state: State,
    number: int,
    files_fn: FilesFn,
    paths_fn: PathsFn,
    result: TendResult,
) -> None:
    """Handle one autobump pull request."""
    info = gh.get(f"{REPO_PREFIX}pulls/{number}").body or {}
    if info.get("state") != "open":
        return
    if number in state.pending_merge:
        outcome = try_merge(
            gh,
            pr=number,
            cfg=cfg,
            state=state,
            paused=False,
            allowlisted_files=lambda sha: files_fn(number, sha),
        )
        if outcome is MergeOutcome.merged:
            state.pending_merge.pop(number, None)
            env.state.save(state)
            result.merged.append(number)
            return
    if info.get("mergeable_state") == "behind":
        base_sha = str((info.get("base") or {}).get("sha", ""))
        head_sha = str((info.get("head") or {}).get("sha", ""))
        if _main_touched(gh, base_sha, paths_fn(number)):
            state.pending_merge.pop(number, None)
            env.state.save(state)
            gh.post(f"{REPO_PREFIX}issues/{number}/labels", {"labels": [REVIEW_LABEL]})
            gh.post(f"{REPO_PREFIX}issues/{number}/comments", {"body": NEEDS_REVIEW_COMMENT})
            result.needs_review.append(number)
            return
        gh.put(f"{REPO_PREFIX}pulls/{number}/update-branch", {"expected_head_sha": head_sha})
        result.updated.append(number)
        return
    done = state.extra.setdefault(STALE_KEY, [])
    if (
        number not in done
        and _is_stale(info, env.clock.now())
        and not required_checks_green(gh, str((info.get("head") or {}).get("sha", "")))
    ):
        gh.post(f"{REPO_PREFIX}issues/{number}/comments", {"body": STALE_COMMENT})
        done.append(number)
        env.state.save(state)
        env.notify(STALE_REASON)
        result.stale.append(number)


def _open_autobump_prs(gh: GitHub) -> list[int]:
    listing = gh.get(f"{REPO_PREFIX}pulls?state=open&base=main&per_page={PER_PAGE}").body or []
    out: list[int] = []
    for item in listing:
        head = item.get("head") or {}
        if (
            BRANCH_RE.fullmatch(str(head.get("ref", "")))
            and (head.get("repo") or {}).get("full_name") == "hey-sotto/sotto"
        ):
            out.append(int(item["number"]))
    return out


def _work(
    env: AutobumpEnv,
    gh: GitHub,
    cfg: Config,
    files_fn: FilesFn,
    paths_fn: PathsFn,
) -> TendResult:
    try:
        state = env.state.load()
    except StateCorruptError:
        log.error("tend: the state file is corrupt; standing down")
        return TendResult("state_corrupt")
    result = TendResult("done")
    _reminder(env, gh, state)
    result.retried = _retry_unpushed(env, gh, state)
    numbers = _open_autobump_prs(gh)
    done = state.extra.get(STALE_KEY)
    if isinstance(done, list):
        done[:] = [n for n in done if n in numbers]  # forget pull requests that are gone
    for number in numbers:
        try:
            _tend_pr(env, gh, cfg, state, number, files_fn, paths_fn, result)
        except AuthError:
            raise
        except (GitHubError, ValueError, KeyError):
            log.warning("tend: pull request %d could not be tended; will retry", number)
    return result


def tend(
    *,
    env: AutobumpEnv,
    gh: GitHub,
    cfg: Config,
    allowlisted_files: FilesFn | None = None,
    allowed_paths: PathsFn | None = None,
) -> TendResult:
    """Run the daily tend step.

    Arguments:
        env: The run environment.
        gh: The GitHub client.
        cfg: The autobump config.
        allowlisted_files: Optional. Returns the allowlisted files (path to bytes) of a pull
            request at a head SHA, hashed against the pending entry. The default reads the
            pull request's own non-removed files through the contents API.
        allowed_paths: Optional. Returns the paths whose change on `main` invalidates a pull
            request's measurements. The default is the pull request's own files plus the
            comparison, the generated pages and `memory.json`.

    Returns:
        What the run did. A stand-down or a fail-closed stop is a status, not an exception.
    """
    if not cfg.enabled:
        log.info("tend: autobump is disabled in the config; standing down")
        return TendResult("disabled")
    outcome = recover(env=env)
    if outcome == "held":
        log.info("tend: another run holds the lock; standing down")
        return TendResult("held")
    if outcome == "failed":
        log.error("tend: recovery failed; autobump is paused")
        return TendResult("restore_failed")
    if paused(env.state_dir):
        log.info("tend: the paused file exists; standing down")
        return TendResult("paused")
    try:
        return _work(
            env,
            gh,
            cfg,
            allowlisted_files or default_allowlisted_files(gh),
            allowed_paths or default_allowed_paths(gh),
        )
    except AuthError:
        reason = 401
    except TokenShapeError:
        reason = 0
    except FailClosed:
        return TendResult("token_failure")
    except GitHubError:
        log.warning("tend: GitHub could not be reached; will retry tomorrow")
        return TendResult("github_error")
    try:
        if reason:
            fail_on_401(env, reason)
        fail_closed(env, "token_failure")
    except FailClosed:
        return TendResult("token_failure")
