#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Build and validate the SOTTO docs site for GitHub Pages.

The published site is the static `docs/` tree served on the custom domain
(sotto.doyled-it.com). This script is the "build" half of issue #61: it validates
the site (the root files Pages needs are present, every relative link on the
published HTML resolves on disk) and, given `--out`, assembles the deployable
artifact by copying the tree into that directory.

The Pages workflow (`.github/workflows/docs.yml`) runs `--docs docs` on every
pull request to gate a broken site before it reaches the live domain, and
`--out _site` on a push to `main` to produce the artifact it deploys. The same
entry point is exercised by `tests/test_docs_build.py`, so the gate the tests pin
and the gate CI runs are one script.

Run from anywhere; paths default to the repository's own `docs/`:

    python scripts/build_docs.py            # validate the site
    python scripts/build_docs.py --out _site  # validate, then assemble the artifact
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCS_DIR = REPO_ROOT / "docs"

# The files the published site must carry at its root: the landing page, the
# custom-domain record, and the marker that opts the tree out of Jekyll so paths
# like `.nojekyll`-adjacent underscored dirs are served verbatim.
REQUIRED_ROOT_FILES = ("index.html", "CNAME", ".nojekyll")

# href/src targets in an HTML document, single- or double-quoted. Good enough for
# the hand-authored design page; the site has no templating layer that would hide
# links from a regex.
_LINK_RE = re.compile(r"""(?:href|src)\s*=\s*(?:"([^"]*)"|'([^']*)')""")


def _is_external(target: str) -> bool:
    """True for a link the on-disk checker should not try to resolve.

    Arguments:
        target: A raw href or src value.

    Returns:
        True for empty, anchor-only, protocol-relative, root-absolute, or scheme
        links (http, https, mailto, tel, data); False for a path relative to the
        current document that resolves under the site tree. A root-absolute link
        (leading `/`) is absolute against the live domain root, not a file under
        `docs/`, so it is treated as external rather than resolved on disk.
    """
    if not target or target.startswith(("#", "/")):
        return True
    return "://" in target or target.startswith(("mailto:", "tel:", "data:"))


def relative_links(html: str) -> list[str]:
    """Site-relative link targets in an HTML document, fragment and query stripped.

    Arguments:
        html: The document text.

    Returns:
        Each relative href/src path, in document order, with any `#fragment` or
        `?query` removed so `setup.md#config` resolves to `setup.md`. External
        and anchor-only links are dropped.
    """
    out: list[str] = []
    for double_quoted, single_quoted in _LINK_RE.findall(html):
        raw = double_quoted or single_quoted
        if _is_external(raw):
            continue
        target = raw.split("#", 1)[0].split("?", 1)[0]
        if target:
            out.append(target)
    return out


def broken_links(docs_dir: Path) -> list[tuple[str, str]]:
    """Relative links in the site's HTML that do not resolve on disk.

    Arguments:
        docs_dir: The site source directory.

    Returns:
        A sorted list of `(html_file, target)` pairs, each path relative to
        `docs_dir`, whose target file or directory is missing.
    """
    broken: list[tuple[str, str]] = []
    for html_path in sorted(docs_dir.rglob("*.html")):
        html = html_path.read_text(encoding="utf-8")
        for target in relative_links(html):
            resolved = (html_path.parent / target).resolve()
            if not resolved.exists():
                broken.append((str(html_path.relative_to(docs_dir)), target))
    return broken


def validate(docs_dir: Path) -> list[str]:
    """Problems that would make the site unpublishable.

    Arguments:
        docs_dir: The site source directory.

    Returns:
        Human-readable problem strings; an empty list means the site is
        publishable. Missing root files and broken landing-page links are
        reported together so one run surfaces every issue.
    """
    problems: list[str] = []
    for name in REQUIRED_ROOT_FILES:
        if not (docs_dir / name).exists():
            problems.append(f"missing required site file: {name}")
    for html_file, target in broken_links(docs_dir):
        problems.append(f"broken link in {html_file}: {target}")
    return problems


def assemble(docs_dir: Path, out_dir: Path) -> None:
    """Copy the docs tree into `out_dir`, replacing any prior contents.

    Arguments:
        docs_dir: The site source directory.
        out_dir: The artifact directory to write; recreated if it exists so a
            stale earlier build cannot leak into the deployed artifact.
    """
    if out_dir.exists():
        shutil.rmtree(out_dir)
    shutil.copytree(docs_dir, out_dir)


def main(argv: list[str] | None = None) -> int:
    """Validate the docs site and, with `--out`, assemble the artifact.

    Arguments:
        argv: Command-line arguments; defaults to `sys.argv[1:]`.

    Returns:
        0 when the site validates (and was assembled if requested), 1 when
        validation fails. Problems are written to stderr.
    """
    parser = argparse.ArgumentParser(description="Build and validate the docs site.")
    parser.add_argument(
        "--docs",
        type=Path,
        default=DOCS_DIR,
        help="the source docs directory (default: the repository's docs/)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="assemble the validated site into this directory (for deploy)",
    )
    args = parser.parse_args(argv)

    problems = validate(args.docs)
    if problems:
        print("docs build: validation failed", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1

    if args.out is not None:
        assemble(args.docs, args.out)
        print(f"docs build: validated and assembled {args.out} from {args.docs}")
    else:
        print("docs build: validation passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
