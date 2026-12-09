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
        listing = (
            gh.get(f"{REPO_PREFIX}issues?state=open&labels={ATTENTION_LABEL}&per_page=100").body
            or []
        )
        found = next(
            (i for i in listing if "pull_request" not in i and i.get("title") == ATTENTION_TITLE),
            None,
        )
        if found is None:
            gh.post(
                f"{REPO_PREFIX}issues",
                {"title": ATTENTION_TITLE, "body": text, "labels": [ATTENTION_LABEL]},
            )
        else:
            gh.post(f"{REPO_PREFIX}issues/{found['number']}/comments", {"body": text})
    except AuthError:
        raise
    except GitHubError:
        log.warning("the attention issue could not be updated")
