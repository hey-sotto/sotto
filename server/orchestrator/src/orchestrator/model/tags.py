# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Model-tag helpers shared by the eval baselines and the prompt notes (#419)."""

import re


def sanitize_tag(tag: str) -> str:
    """Turn a model tag into a filesystem-safe file stem.

    Arguments:
        tag: The raw model tag, e.g. "gemma4:26b-mlx".

    Returns:
        The tag with ':' and '/' replaced by '_', hyphens preserved.
    """
    return re.sub(r"[:/]", "_", tag)


def canonical_tag(tag: str) -> str:
    """Spell a tag the way Ollama resolves it, so one model has one spelling.

    Ollama treats an untagged name as `:latest`. A ':' only counts as a tag
    separator in the last '/'-separated segment, so a registry port such as
    `localhost:5000/org/model` is still untagged.

    Arguments:
        tag: The raw model tag.

    Returns:
        The tag unchanged when its last segment carries a ':', otherwise the
        tag with ':latest' appended.
    """
    last_segment = tag.rsplit("/", 1)[-1]
    return tag if ":" in last_segment else f"{tag}:latest"
