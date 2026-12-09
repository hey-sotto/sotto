# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Post to the "Engine autobump needs attention" issue (#53, spec section 10)."""

from __future__ import annotations

import logging
from typing import Any

from orchestrator.eval.autobump.github import REPO_PREFIX, AuthError, GitHub, GitHubError
from orchestrator.eval.autobump.pr_text import (
    ATTENTION_LABEL,
    ATTENTION_TITLE,
    render_issue_comment,
)

log = logging.getLogger(__name__)


def _find_issue(gh: GitHub) -> dict[str, Any] | None:
    """Return the open attention issue, or None."""
    listing = (
        gh.get(f"{REPO_PREFIX}issues?state=open&labels={ATTENTION_LABEL}&per_page=100").body or []
    )
    return next(
        (i for i in listing if "pull_request" not in i and i.get("title") == ATTENTION_TITLE),
        None,
    )


def post_text(gh: GitHub, text: str) -> None:
    """Post fixed text on the attention issue, opening the issue when absent.

    Arguments:
        gh: The GitHub client.
        text: The comment text (built from a fixed template by the caller).

    Raises:
        GitHubError: A call failed (an `AuthError` when the token is rejected).
    """
    found = _find_issue(gh)
    if found is None:
        gh.post(
            f"{REPO_PREFIX}issues",
            {"title": ATTENTION_TITLE, "body": text, "labels": [ATTENTION_LABEL]},
        )
    else:
        gh.post(f"{REPO_PREFIX}issues/{found['number']}/comments", {"body": text})


def close_attention(gh: GitHub) -> None:
    """Close the open attention issue, if there is one.

    Arguments:
        gh: The GitHub client.

    Raises:
        GitHubError: A call failed (an `AuthError` when the token is rejected).
    """
    found = _find_issue(gh)
    if found is not None:
        gh.patch(
            f"{REPO_PREFIX}issues/{found['number']}",
            {"state": "closed", "state_reason": "completed"},
        )


def post_attention(gh: GitHub, event: str, **kwargs: Any) -> None:
    """Post one fixed-template comment on the attention issue, opening the issue when absent.

    Best effort: a failed post never changes a run's outcome. A rejected token still raises so
    the caller can fail closed.

    Arguments:
        gh: The GitHub client.
        event: One of the `pr_text.render_issue_comment` event names.
        **kwargs: The fields of `render_issue_comment` for that event.

    Raises:
        AuthError: GitHub rejected the token.
    """
    text = render_issue_comment(event, **kwargs)
    try:
        post_text(gh, text)
    except AuthError:
        raise
    except GitHubError:
        log.warning("the attention issue could not be updated")
