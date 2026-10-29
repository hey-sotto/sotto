# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""CLI entry point for generating the design-site evaluation pages.

Renders `docs/evaluations.html` and `docs/evaluations-methodology.html` from the
committed eval data. Runnable as `python -m orchestrator.eval.pagegen`.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from orchestrator.eval.pagegen.assemble import generate


def _default_out_dir() -> Path:
    """Resolve the repo `docs/` directory by walking up from this file.

    Returns:
        The first ancestor directory of this file that contains a `docs`
        subdirectory, joined with `docs`.

    Raises:
        RuntimeError: If no ancestor directory contains a `docs` subdirectory.
    """
    for ancestor in Path(__file__).resolve().parents:
        candidate = ancestor / "docs"
        if candidate.is_dir():
            return candidate

    raise RuntimeError("could not locate a repo 'docs' directory above this file")


def _default_templates_dir() -> Path:
    """Return the package's own `templates` directory."""
    return Path(__file__).parent / "templates"


def main() -> None:
    """Parse CLI arguments, generate both evaluation pages, and print their paths."""
    parser = argparse.ArgumentParser(
        description="Generate the design-site model-evaluation pages.",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path("eval"),
        help="Path to the committed eval data directory (default: eval).",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Directory to write the rendered pages into (default: the repo docs/).",
    )
    parser.add_argument(
        "--templates-dir",
        type=Path,
        default=None,
        help="Path to the pagegen templates directory (default: the package templates/).",
    )
    args = parser.parse_args()

    out_dir = args.out_dir if args.out_dir is not None else _default_out_dir()
    templates_dir = (
        args.templates_dir if args.templates_dir is not None else _default_templates_dir()
    )

    written = generate(args.data_dir, out_dir, templates_dir)
    for path in written:
        print(path)


if __name__ == "__main__":
    main()
