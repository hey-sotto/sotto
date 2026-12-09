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
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal, NamedTuple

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
from orchestrator.eval.autobump.pr_text import (
    REVIEW_LABEL,
    render_needs_review_comment,
    render_reminder,
    render_stale_comment,
)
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
OVERSIZE = b"\x00oversize\x00"
MAX_PAGES = 3
PER_PAGE = 100
NOTIFIED_KEY = "review_notified"
NEEDS_REVIEW_REASON = "needs_review"
LABELED_KEY = "review_labeled"
COMMENTED_KEY = "review_commented"
MARKER_KEYS = (STALE_KEY, LABELED_KEY, COMMENTED_KEY, NOTIFIED_KEY)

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


class _Listing(NamedTuple):
    items: list[dict[str, Any]]
    truncated: bool
    headers: Mapping[str, str]


def _paged(gh: GitHub, path: str) -> _Listing:
    """Read a paged list up to `MAX_PAGES` pages.

    Arguments:
        gh: The GitHub client.
        path: A repository path, with or without a query string.

    Returns:
        The items, whether the listing was cut short (the last page was still full) and the
        first response's headers.
    """
    items: list[dict[str, Any]] = []
    headers: Mapping[str, str] = {}
    joiner = "&" if "?" in path else "?"
    for page in range(1, MAX_PAGES + 1):
        response = gh.get(f"{path}{joiner}per_page={PER_PAGE}&page={page}")
        headers = headers or response.headers
        batch = response.body or []
        items += batch
        if len(batch) < PER_PAGE:
            return _Listing(items, False, headers)
    # Every page was full: the list is cut short only when one more page has something in it.
    more = gh.get(f"{path}{joiner}per_page={PER_PAGE}&page={MAX_PAGES + 1}").body or []
    return _Listing(items, bool(more), headers)


def _pr_files(gh: GitHub, number: int) -> list[dict[str, Any]]:
    """List the files of a pull request.

    Raises:
        ValueError: The listing is longer than `MAX_PAGES` pages, so it cannot be trusted.
    """
    files, truncated, _ = _paged(gh, f"{REPO_PREFIX}pulls/{number}/files")
    if truncated:
        log.warning("tend: pull request %d has too many files to list", number)
        raise ValueError("too many files")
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
            body = gh.get(f"{REPO_PREFIX}contents/{name}?ref={sha}").body
            if not isinstance(body, dict) or body.get("encoding") != "base64":
                # Too large for the contents API (over 1 MB): no bytes, so it can never match
                # the recorded hash and the merge gate stays closed.
                out[name] = OVERSIZE + name.encode()
                continue
            out[name] = base64.b64decode(body.get("content", ""))
        return out

    return files


def _main_touched(gh: GitHub, base_sha: str, allowed: frozenset[str]) -> bool:
    """Whether `main` changed an allowed path since `base_sha`. Unsure counts as yes.

    Arguments:
        gh: The GitHub client.
        base_sha: The tip of `main` the branch was cut from, recorded when the PR opened.
        allowed: The paths that matter.

    Returns:
        True when a newer commit on `main` touched an allowed path, or when the history could
        not be read back to `base_sha` within the page and commit limits.
    """
    commits = _paged(gh, f"{REPO_PREFIX}commits?sha=main")
    newer: list[str] = []
    for commit in commits.items:
        if commit["sha"] == base_sha:
            break
        newer.append(str(commit["sha"]))
    else:
        log.warning("tend: the fork point is not in the recent history of main")
        return True
    if len(newer) > MAX_COMMITS:
        return True
    for sha in newer:
        detail = gh.get(f"{REPO_PREFIX}commits/{sha}").body or {}
        if any(f.get("filename") in allowed for f in detail.get("files", [])):
            return True
    return False


def _reminder(env: AutobumpEnv, gh: GitHub, state: State) -> None:
    """Open, update or close the token expiry reminder issue."""
    issues, truncated, headers = _paged(
        gh, f"{REPO_PREFIX}issues?state=open&labels={REMINDER_LABEL}"
    )
    expiry = require_unexpired(env, require_expiry(env, headers), env.clock.now().date())
    existing = next(
        (
            i
            for i in issues
            if "pull_request" not in i and str(i.get("title", "")).startswith(REMINDER_TITLE)
        ),
        None,
    )
    action = expiry_action(expiry, env.clock.now().date(), existing is not None)
    if truncated and existing is None:
        log.warning("tend: too many open issues to find the reminder; not opening another")
        action = "none"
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
    `content_hash`, plus `base_sha` (the main tip the branch was cut from). A stored result
    without `base_sha` still retries; the PR then goes to review when it falls behind.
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
            base_sha=stored.get("base_sha"),
            on_created=lambda _n: env.state.save(state),  # keep a created PR's number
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


def _markers(state: State, key: str) -> list[int]:
    """The marker list for a key; a stored value that is not a list counts as empty."""
    value = state.extra.get(key)
    return value if isinstance(value, list) else []


def _marked(state: State, key: str, number: int) -> bool:
    return number in _markers(state, key)


def _mark(env: AutobumpEnv, state: State, key: str, number: int) -> None:
    state.extra[key] = [*_markers(state, key), number]
    env.state.save(state)


def _flag_for_review(env: AutobumpEnv, gh: GitHub, state: State, number: int) -> None:
    """Label and comment once, then drop the pending entry.

    The entry is dropped last, so a failed call leaves it in place and the next run retries.
    The markers keep a retry from posting the label or the comment twice.
    """
    if not _marked(state, LABELED_KEY, number):
        gh.post(f"{REPO_PREFIX}issues/{number}/labels", {"labels": [REVIEW_LABEL]})
        _mark(env, state, LABELED_KEY, number)
    if not _marked(state, COMMENTED_KEY, number):
        gh.post(f"{REPO_PREFIX}issues/{number}/comments", {"body": render_needs_review_comment()})
        _mark(env, state, COMMENTED_KEY, number)
    if not _marked(state, NOTIFIED_KEY, number):
        env.notify(NEEDS_REVIEW_REASON)
        _mark(env, state, NOTIFIED_KEY, number)
    state.pending_merge.pop(number, None)
    env.state.save(state)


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
    entry = state.pending_merge.get(number)
    if info.get("mergeable_state") == "behind" and entry is not None:
        head_sha = str((info.get("head") or {}).get("sha", ""))
        try:
            touched = entry.base_sha is None or _main_touched(gh, entry.base_sha, paths_fn(number))
        except ValueError:
            touched = True  # the file list is too long to trust
        if touched:
            _flag_for_review(env, gh, state, number)
            result.needs_review.append(number)
            return
        gh.put(f"{REPO_PREFIX}pulls/{number}/update-branch", {"expected_head_sha": head_sha})
        result.updated.append(number)
        return
    if _marked(state, STALE_KEY, number) or not _is_stale(info, env.clock.now()):
        return
    head = str((info.get("head") or {}).get("sha", ""))
    if _marked(state, LABELED_KEY, number):
        # Flagged for review and still open after the window: ask for attention, no new comment
        # (the comment text is about failing checks).
        _mark(env, state, STALE_KEY, number)
        env.notify(STALE_REASON)
        result.stale.append(number)
    elif not required_checks_green(gh, head):
        gh.post(f"{REPO_PREFIX}issues/{number}/comments", {"body": render_stale_comment()})
        _mark(env, state, STALE_KEY, number)
        env.notify(STALE_REASON)
        result.stale.append(number)


def _open_autobump_prs(gh: GitHub) -> list[int]:
    listing = _paged(gh, f"{REPO_PREFIX}pulls?state=open&base=main")
    if listing.truncated:
        log.warning("tend: more open pull requests than were read; some may be skipped")
    out: list[int] = []
    for item in listing.items:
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
    pruned = False
    for key in MARKER_KEYS:  # forget pull requests that are gone
        kept = [n for n in _markers(state, key) if n in numbers]
        if key in state.extra and kept != state.extra[key]:
            state.extra[key] = kept
            pruned = True
    if pruned:
        env.state.save(state)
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
    # recover runs before the paused check on purpose: tend is the daily net that revives the
    # brain after a crashed window even while paused, and recover never clears `paused`.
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
