#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Deterministic work selector for the SOTTO autonomous engine.

Reads the active milestone and kill switch from automation/STATE.json, then
computes which issues in that milestone are actionable right now: open, not
blocked on an unfinished dependency, and not reserved for a human or already in
flight. State lives entirely in GitHub (issue state, labels, dependency notes)
so any session, foreground or scheduled, resumes from the same truth.

The active milestone is a floor rather than a hard filter: when it has no ready
work left (only human-gated or blocked issues remain, as at the tail of a phase
whose field test or decision waits on later work), selection falls through to the
next milestone in phase order, so the engine keeps building the next phase instead
of idling. Cross-milestone dependencies still hold because readiness is computed
against every issue, not just the current milestone.

Usage:
    python automation/next_issue.py            # print the next issue as JSON
    python automation/next_issue.py --list     # print ready/blocked breakdown
    python automation/next_issue.py --sync-labels  # fix blocked/status:ready labels

Dependency notes are parsed from either a "## Depends on" body section or a
comment line beginning with "Depends on:", both referencing issues by number. Comment
lines count only from ALLOWED_DEP_AUTHORS (the repo owner by default); body lines always count.
A dependency is satisfied when that issue is closed or carries status:done.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO = "doyled-it/sotto"
STATE_PATH = Path(__file__).resolve().parent / "STATE.json"
# Only these logins may declare a dependency in an issue comment. A public repo lets anyone
# comment, so an untrusted "Depends on" line must never gate or unblock work.
ALLOWED_DEP_AUTHORS: tuple[str, ...] = (REPO.split("/")[0],)

_RESERVED = {"status:needs-human", "status:in-progress", "status:done"}
_REF = re.compile(r"#(\d+)")
_PHASE = re.compile(r"[Pp]hase\s+(\d+)")


def _gh_json(args: list[str]) -> Any:
    out = subprocess.run(["gh", *args], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def read_state() -> dict[str, Any]:
    """Read the kill switch and active milestone."""
    return json.loads(STATE_PATH.read_text())


def _phase_num(title: str) -> int:
    """Order key parsed from a milestone title (its phase number)."""
    match = _PHASE.search(title or "")
    return int(match.group(1)) if match else 999


def open_milestone_titles() -> list[str]:
    """Open milestone titles, ordered by phase number."""
    data = _gh_json(["api", f"repos/{REPO}/milestones"])
    return sorted((m["title"] for m in data), key=_phase_num)


def _labels(issue: dict[str, Any]) -> set[str]:
    return {label["name"] for label in issue.get("labels", [])}


def parse_deps(number: int, body: str) -> set[int]:
    """Parse dependency issue numbers from a body, fetching comments if absent."""
    deps: set[int] = set()
    if "## Depends on" in body:
        section = body.split("## Depends on", 1)[1].split("\n## ", 1)[0]
        deps |= {int(n) for n in _REF.findall(section)}
    for line in body.splitlines():
        if line.strip().lower().startswith("depends on"):
            deps |= {int(n) for n in _REF.findall(line)}
    if not deps:
        # New-style issues record the dependency as a comment.
        comments = _gh_json(
            ["issue", "view", str(number), "--repo", REPO, "--json", "comments"]
        ).get("comments", [])
        for comment in comments:
            login = (comment.get("author") or {}).get("login")
            if login not in ALLOWED_DEP_AUTHORS:
                continue
            for line in comment.get("body", "").splitlines():
                if line.strip().lower().startswith("depends on"):
                    deps |= {int(n) for n in _REF.findall(line)}
    deps.discard(number)
    return deps


def _is_satisfied(dep: int, index: dict[int, dict[str, Any]]) -> bool:
    info = index.get(dep)
    if info is None:
        return False
    return info["state"] == "CLOSED" or "status:done" in info["labels"]


def evaluate(milestone: str) -> dict[str, Any]:
    """Classify every open issue in the milestone as ready, blocked, or reserved."""
    all_issues = _gh_json(
        ["issue", "list", "--repo", REPO, "--state", "all", "--limit", "400",
         "--json", "number,state,labels"]
    )
    index = {
        it["number"]: {"state": it["state"], "labels": {label["name"] for label in it["labels"]}}
        for it in all_issues
    }
    open_in_ms = _gh_json(
        ["issue", "list", "--repo", REPO, "--milestone", milestone, "--state", "open",
         "--limit", "200", "--json", "number,title,labels,body"]
    )

    ready, blocked, reserved = [], [], []
    for issue in sorted(open_in_ms, key=lambda i: i["number"]):
        labels = _labels(issue)
        if "epic" in labels:
            # Epics are trackers, not implementable work; their sub-issues are.
            continue
        if labels & _RESERVED:
            reserved.append({"number": issue["number"], "title": issue["title"]})
            continue
        deps = parse_deps(issue["number"], issue.get("body", ""))
        unmet = sorted(d for d in deps if not _is_satisfied(d, index))
        entry = {
            "number": issue["number"],
            "title": issue["title"],
            "is_foundation": "foundation" in labels,
            "unmet_deps": unmet,
        }
        (ready if not unmet else blocked).append(entry)

    # Foundation first, then lowest number.
    ready.sort(key=lambda e: (not e["is_foundation"], e["number"]))
    return {"milestone": milestone, "ready": ready, "blocked": blocked, "reserved": reserved}


def sync_labels(report: dict[str, Any]) -> list[str]:
    """Reconcile blocked / status:ready labels with computed readiness."""
    actions: list[str] = []
    for entry in report["ready"]:
        subprocess.run(
            ["gh", "issue", "edit", str(entry["number"]), "--repo", REPO,
             "--remove-label", "blocked", "--add-label", "status:ready"],
            capture_output=True, text=True,
        )
        actions.append(f"#{entry['number']} -> status:ready")
    for entry in report["blocked"]:
        subprocess.run(
            ["gh", "issue", "edit", str(entry["number"]), "--repo", REPO,
             "--remove-label", "status:ready", "--add-label", "blocked"],
            capture_output=True, text=True,
        )
        actions.append(f"#{entry['number']} -> blocked (waiting on {entry['unmet_deps']})")
    return actions


def recover_stale() -> list[str]:
    """Reset crashed claims so an interrupted run self-heals.

    A status:in-progress issue with no open PR is a claim left behind by a run
    that died (for example on a usage limit) before opening its PR. Flip it back
    to status:ready so the next run picks it up again.

    Returns:
        Human-readable descriptions of the recoveries performed.
    """
    actions: list[str] = []
    in_progress = _gh_json(
        ["issue", "list", "--repo", REPO, "--state", "open", "--label", "status:in-progress",
         "--json", "number,title", "--limit", "100"]
    )
    if not in_progress:
        return actions
    open_prs = _gh_json(
        ["pr", "list", "--repo", REPO, "--state", "open",
         "--json", "number,title,body,headRefName", "--limit", "100"]
    )

    def has_open_pr(number: int) -> bool:
        tag = f"#{number}"
        suffix = f"-{number}"
        for pr in open_prs:
            text = (pr.get("title") or "") + (pr.get("body") or "")
            if tag in text or (pr.get("headRefName") or "").endswith(suffix):
                return True
        return False

    for issue in in_progress:
        number = issue["number"]
        if not has_open_pr(number):
            subprocess.run(
                ["gh", "issue", "edit", str(number), "--repo", REPO,
                 "--remove-label", "status:in-progress", "--add-label", "status:ready"],
                capture_output=True, text=True,
            )
            actions.append(f"#{number} recovered (stale claim, no open PR) -> status:ready")
    return actions


def main() -> int:
    parser = argparse.ArgumentParser(description="SOTTO autonomous work selector")
    parser.add_argument("--list", action="store_true", help="print ready/blocked breakdown")
    parser.add_argument("--sync-labels", action="store_true", help="fix blocked/ready labels")
    parser.add_argument("--recover", action="store_true", help="reset stale in-progress claims")
    args = parser.parse_args()

    if args.recover:
        print(json.dumps({"recovered": recover_stale()}, indent=2))
        return 0

    state = read_state()
    if state.get("paused") or not state.get("active_milestone"):
        print(json.dumps({"paused": True, "next": None}))
        return 0

    active = state["active_milestone"]

    if args.list or args.sync_labels:
        report = evaluate(active)
        if args.sync_labels:
            report["label_actions"] = sync_labels(report)
        print(json.dumps(report, indent=2))
        return 0

    # The active milestone is a floor. Try it, then fall through to later
    # milestones in phase order until one has ready work, so a phase whose only
    # remaining issues are human-gated (a field test, a decision) does not stall
    # the engine. Return the first ready issue from the earliest such milestone.
    floor = _phase_num(active)
    for milestone in open_milestone_titles():
        if _phase_num(milestone) < floor:
            continue
        report = evaluate(milestone)
        if report["ready"]:
            result = {"paused": False, "milestone": milestone, "next": report["ready"][0]}
            if milestone != active:
                result["advanced_from"] = active
            print(json.dumps(result))
            return 0

    print(json.dumps({"paused": False, "milestone": active, "next": None}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
