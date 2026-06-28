#!/usr/bin/env python3
"""Deterministic work selector for the SOTTO autonomous engine.

Reads the active milestone and kill switch from automation/STATE.json, then
computes which issues in that milestone are actionable right now: open, not
blocked on an unfinished dependency, and not reserved for a human or already in
flight. State lives entirely in GitHub (issue state, labels, dependency notes)
so any session, foreground or scheduled, resumes from the same truth.

Usage:
    python automation/next_issue.py            # print the next issue as JSON
    python automation/next_issue.py --list     # print ready/blocked breakdown
    python automation/next_issue.py --sync-labels  # fix blocked/status:ready labels

Dependency notes are parsed from either a "## Depends on" body section or a
comment line beginning with "Depends on:", both referencing issues by number.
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

_RESERVED = {"status:needs-human", "status:in-progress", "status:done"}
_REF = re.compile(r"#(\d+)")


def _gh_json(args: list[str]) -> Any:
    out = subprocess.run(["gh", *args], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def read_state() -> dict[str, Any]:
    """Read the kill switch and active milestone."""
    return json.loads(STATE_PATH.read_text())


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


def main() -> int:
    parser = argparse.ArgumentParser(description="SOTTO autonomous work selector")
    parser.add_argument("--list", action="store_true", help="print ready/blocked breakdown")
    parser.add_argument("--sync-labels", action="store_true", help="fix blocked/ready labels")
    args = parser.parse_args()

    state = read_state()
    if state.get("paused") or not state.get("active_milestone"):
        print(json.dumps({"paused": True, "next": None}))
        return 0

    report = evaluate(state["active_milestone"])

    if args.sync_labels:
        report["label_actions"] = sync_labels(report)
    if args.list or args.sync_labels:
        print(json.dumps(report, indent=2))
        return 0

    nxt = report["ready"][0] if report["ready"] else None
    print(json.dumps({"paused": False, "milestone": report["milestone"], "next": nxt}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
