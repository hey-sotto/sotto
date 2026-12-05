# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Guards for the release pipeline's trust boundaries that live in this repo.

Covers the sherpa model fetch (every download is hash-checked before use), ``package.sh`` and
the owner runbook in ``mac-app/README.md``. The release workflow itself (least privilege, tag
validation, no secret job-wide) is not in this repo: it is ``release.yml`` in the private
``sotto-ops`` repo, with its own tests there. Nothing here touches the network or a real key:
the fetch runs against a stub ``curl``.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
FETCH = REPO_ROOT / "scripts" / "fetch-sherpa-models.sh"
MANIFEST = REPO_ROOT / "scripts" / "sherpa-models.sha256"
PACKAGE_SH = REPO_ROOT / "mac-app" / "scripts" / "package.sh"
README = REPO_ROOT / "mac-app" / "README.md"

AAR = "sherpa-onnx-1.13.3.aar"


def _manifest_names() -> list[str]:
    lines = MANIFEST.read_text().splitlines()
    return [ln.split()[1] for ln in lines if ln.strip() and not ln.startswith("#")]


# --- fetch-sherpa-models.sh ---------------------------------------------------------


def test_the_manifest_covers_every_download_in_the_script() -> None:
    script = FETCH.read_text()
    urls = re.findall(r'fetch "https://[^"]*/([^"/]+)"', script)
    assert len(urls) == 6
    urls = [u.replace("${V}", "1.13.3") for u in urls]
    assert sorted(urls) == sorted(_manifest_names())
    for line in MANIFEST.read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            assert re.fullmatch(r"[0-9a-f]{64}  \S+", line)


def test_the_fetch_script_fails_on_http_errors_and_pins_what_it_runs() -> None:
    script = FETCH.read_text()
    for line in script.splitlines():
        if "curl " in line and not line.lstrip().startswith("#"):
            assert "--fail" in line, line
    assert "--with sentencepiece " not in script
    assert "sentencepiece==" in script


@pytest.fixture
def tree(tmp_path: Path) -> dict[str, Any]:
    """A copy of the script and a manifest in a scratch tree, with a stub curl on PATH."""
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(FETCH, root / "scripts" / FETCH.name)
    bodies = tmp_path / "bodies"
    bodies.mkdir()
    stub = tmp_path / "bin"
    stub.mkdir()
    curl = stub / "curl"
    # Writes bodies/<file name of the url> to the -o target; fails (like --fail) if absent.
    curl.write_text(
        "#!/bin/bash\n"
        "while [[ $# -gt 0 ]]; do\n"
        '  case "$1" in -o) out="$2"; shift;; http*) url="$1";; esac; shift\n'
        "done\n"
        'src="$BODIES/${url##*/}"\n'
        '[[ -f "$src" ]] || exit 22\n'
        'cp "$src" "$out"\n'
    )
    curl.chmod(curl.stat().st_mode | stat.S_IXUSR)
    return {
        "root": root,
        "bodies": bodies,
        "env": {"PATH": f"{stub}:/usr/bin:/bin", "BODIES": str(bodies)},
    }


def _run_fetch(tree: dict[str, Any]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(tree["root"] / "scripts" / FETCH.name)],
        env=tree["env"],
        capture_output=True,
        text=True,
    )


def _write_manifest(tree: dict[str, Any], entries: dict[str, bytes]) -> None:
    lines = [f"{hashlib.sha256(b).hexdigest()}  {n}" for n, b in entries.items()]
    (tree["root"] / "scripts" / MANIFEST.name).write_text("\n".join(lines) + "\n")


def test_a_wrong_hash_fails_and_installs_nothing(tree: dict[str, Any]) -> None:
    (tree["bodies"] / AAR).write_bytes(b"tampered")
    _write_manifest(tree, {AAR: b"the real aar"})
    result = _run_fetch(tree)
    assert result.returncode != 0
    assert AAR in result.stderr and "expected" in result.stderr
    assert not list((tree["root"] / "app").rglob("*.aar"))


def test_a_download_with_no_manifest_line_fails(tree: dict[str, Any]) -> None:
    (tree["bodies"] / AAR).write_bytes(b"x")
    _write_manifest(tree, {"other.tar.bz2": b"y"})
    result = _run_fetch(tree)
    assert result.returncode != 0
    assert "no sha256" in result.stderr


def test_a_correct_hash_is_installed_then_the_next_download_is_checked(
    tree: dict[str, Any],
) -> None:
    body = b"the real aar"
    (tree["bodies"] / AAR).write_bytes(body)
    stt = "sherpa-onnx-streaming-zipformer-en-2023-06-21.tar.bz2"
    (tree["bodies"] / stt).write_bytes(b"swapped")
    _write_manifest(tree, {AAR: body, stt: b"the real stt"})
    result = _run_fetch(tree)
    assert (tree["root"] / "app" / "app" / "libs" / AAR).read_bytes() == body
    assert result.returncode != 0
    assert stt in result.stderr


def test_a_failed_download_is_an_error_not_a_saved_error_page(tree: dict[str, Any]) -> None:
    _write_manifest(tree, {AAR: b"x"})
    result = _run_fetch(tree)
    assert result.returncode != 0
    assert not list((tree["root"] / "app").rglob("*.aar"))


# --- package.sh and the README ------------------------------------------------------


def test_the_suite_version_probe_is_fatal_and_locked() -> None:
    script = PACKAGE_SH.read_text()
    assert "falling back to v1" not in script
    probe = script.split("eval_suite_version=", 1)[1].split("eval_baselines_src", 1)[0]
    assert "uv run --locked" in probe
    assert "2>/dev/null" not in probe
    assert "exit 1" in probe


def test_the_readme_matches_the_release_pipeline() -> None:
    text = README.read_text()
    release = text.split("#### Automated releases (CI)", 1)[1].split(
        "## Why a native supervisor", 1
    )[0]
    flat = " ".join(release.split())
    assert "sotto-ops" in release
    assert "has no self-hosted job" in release
    assert "version-bump.yml" in release
    assert (
        "gh workflow run release.yml --repo hey-sotto/sotto-ops --ref main -f tag=vX.Y.Z" in release
    )
    assert "hey-sotto/sotto-ops/.github/workflows/release.yml@refs/heads/main" in release
    assert "from the login keychain" not in release
    assert "four `SOTTO_*` values are not secret" not in release
    assert "not a security boundary" in release
    assert "single-writer" in flat
    assert "Your dispatch is the approval" in flat
    assert "RELEASE_AUDIT_TOKEN" in release and "SOTTO_RELEASES_TOKEN" in release
    assert "30 days" in flat
    assert "dedicated macOS user" in flat
    assert "can read what its user can read" in flat
    assert "tag ruleset" in flat
    # The old environment gate is gone everywhere in the guide.
    for stale in (
        "approve twice",
        "Prevent self-review",
        "required reviewer",
        "RELEASE_ENV_READ_TOKEN",
        "Gradle never sees",
        "--env release",
    ):
        assert stale not in text, stale
    assert "could not dispatch" not in text
    assert "dispatches `release.yml`" not in text
    assert "sotto.icns" not in text.lower()
    assert "AppIcon.icns" in text
    for word in ("EvalData", "suite_version", "comparison.json"):
        assert word in text


def test_the_guides_say_the_release_runs_from_sotto_ops() -> None:
    for guide in (README.parent / "CLAUDE.md", REPO_ROOT / "deploy" / "CLAUDE.md"):
        assert "sotto-ops" in guide.read_text(), guide
    assert "sotto-ops" in (REPO_ROOT / "CLAUDE.md").read_text()
    assert not (REPO_ROOT / ".github" / "workflows" / "release.yml").exists()
    assert not (REPO_ROOT / ".github" / "workflows" / "ci-gpu.yml").exists()


def test_the_mac_app_guide_describes_the_single_writer_gate() -> None:
    guide = (README.parent / "CLAUDE.md").read_text()
    flat = " ".join(guide.split())
    for stale in ("Prevent self-review", "required reviewer", "Gradle never sees"):
        assert stale not in flat, stale
    assert "single-writer" in flat
    assert "dispatch is the approval" in flat
    assert "can read what its user can read" in flat
    assert "hosted" in flat
    # The release section keeps readable line lengths.
    section = guide.split("- **Signing and notary material never goes", 1)[1].split(
        "- The release pipeline's tests live in", 1
    )[0]
    assert max(len(line) for line in section.splitlines()) <= 100


def test_the_bump_workflow_no_longer_dispatches_the_release() -> None:
    bump = (REPO_ROOT / ".github" / "workflows" / "version-bump.yml").read_text()
    assert "gh workflow run" not in bump
    assert "actions: write" not in bump
    assert "sotto-ops" in bump


def test_the_bump_pushes_with_the_deploy_key_not_a_token() -> None:
    bump = (REPO_ROOT / ".github" / "workflows" / "version-bump.yml").read_text()
    assert "RELEASE_TOKEN" not in bump
    assert re.search(r"^\s*token:", bump, re.MULTILINE) is None
    jobs = yaml.safe_load(bump)["jobs"]
    checkout = next(
        s for s in jobs["bump"]["steps"] if str(s.get("uses", "")).startswith("actions/checkout@")
    )
    assert checkout["with"]["ssh-key"] == "${{ secrets.RELEASE_DEPLOY_KEY }}"
    # The push relies on checkout keeping the key for the job.
    assert "persist-credentials" not in checkout["with"]
    # The key appears once, in that checkout, and nowhere else in the file.
    assert bump.count("secrets.") == 1


def test_the_bump_key_is_reachable_only_from_main() -> None:
    bump = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "version-bump.yml").read_text())
    # PyYAML reads the bare `on` key as True.
    trigger = bump.get("on", bump.get(True))
    # A pull_request run would use the pull request's own copy of this file.
    assert trigger == {"push": {"branches": ["main"]}}
    jobs = bump["jobs"]
    assert jobs["bump"]["environment"] == "version-bump"
    assert jobs["bump"]["permissions"] == {"contents": "read", "pull-requests": "read"}
    assert "environment" not in jobs["label"]


# --- the update feed wiring ----------------------------------------------------------

FEED_KEY = "SOTTO_UPDATE_FEED_URL"
PUBKEY_KEY = "SOTTO_UPDATE_PUBLIC_KEY"
DOCUMENTED_FEED = "https://sotto.doyled-it.com/appcast.xml"


def test_the_documented_feed_url_is_https_and_names_the_workflow_key() -> None:
    text = README.read_text()
    assert f"{FEED_KEY}={DOCUMENTED_FEED}" in text
    assert DOCUMENTED_FEED.startswith("https://")
    assert "docs/appcast.xml" in text
    assert PUBKEY_KEY in text.split("#### Automated releases (CI)", 1)[1]


def test_the_owner_runbook_lists_steps_a_to_f_in_order() -> None:
    text = README.read_text()
    runbook = text.split("### Owner runbook: the first release", 1)[1].split(
        "## Why a native supervisor", 1
    )[0]
    positions = [runbook.index(f"**{letter}. ") for letter in "ABCDEF"]
    assert positions == sorted(positions)
    for needle in (
        "make-appcast.sh",
        "gh release edit vX.Y.Z --draft=false",
        "wake-models-v1",
        "RELEASE_AUDIT_TOKEN",
        "rulesets",
        "apksigner verify --print-certs",
        "bundle-style",
    ):
        assert needle in runbook, needle
    assert (REPO_ROOT / "mac-app" / "scripts" / "make-appcast.sh").is_file()
    assert "—" not in text


def _runbook() -> str:
    text = (
        README.read_text()
        .split("### Owner runbook: the first release", 1)[1]
        .split("## Why a native supervisor", 1)[0]
    )
    return " ".join(text.split())


def _step(letter: str) -> str:
    runbook = _runbook()
    start = runbook.index(f"**{letter}. ")
    nxt = {"C": "4. **Environment", "E": "7. **F.", "F": "\0"}.get(letter, "\0")
    end = runbook.find(nxt, start + 1)
    return runbook[start:] if end < 0 else runbook[start:end]


def test_step_f_puts_the_apk_digest_in_the_notes_before_publishing() -> None:
    f = _step("F")
    assert "gh release edit vX.Y.Z --notes-file" in f
    assert "APK signing certificate SHA-256:" in f
    assert f.index("--notes-file") < f.index("--draft=false")
    assert "docs/quickstart.md" in f


def test_step_f_stops_unless_the_download_works_anonymously() -> None:
    f = _step("F")
    assert 'curl -fsSIL "' in f
    assert "private window" in f
    assert "Confirm the release is public" in " ".join(f.split())
    assert "repository is private" not in f
    assert "repository visibility" not in f
    assert f.index("curl -fsSIL") < f.index("--draft=false")


def test_step_e_is_a_browser_download_with_a_quarantine_precondition() -> None:
    e = _step("E")
    assert "xattr -p com.apple.quarantine" in e
    assert "gh release download" not in e


def test_step_c_writes_the_private_key_straight_to_a_file() -> None:
    c = _step("C")
    assert "plain terminal with no agent attached" in c


def test_the_runbook_wording_fixes() -> None:
    runbook = _runbook()
    assert "only step F makes the app release public" in runbook
    assert "the tag that `app/wakeword-models.sha256` names (`wake-models-v1`)" in runbook
    assert "a release PR (or this one) labeled `version:minor`" in runbook
    assert "[skip claude-md]" in _step("F")


def test_publishing_a_release_does_not_print_the_private_key_to_the_terminal() -> None:
    text = (
        README.read_text().split("### Publishing a release", 1)[1].split("### Owner runbook", 1)[0]
    )
    assert "umask 077" in text
    assert "sed -n 's/^public: //p'" in text
    assert "rm ~/.config/sotto/update-key.pair" in text
    assert "plain terminal with no agent attached" in text
    assert "in an editor" not in text


def test_step_c_removes_a_partial_key_when_keygen_fails() -> None:
    text = (
        README.read_text().split("### Publishing a release", 1)[1].split("### Owner runbook", 1)[0]
    )
    assert "set -e" in text
    assert "|| rm -f ~/.config/sotto/update-key" in text


def test_quickstart_says_to_skip_the_pairing_step_before_the_services_run() -> None:
    quickstart = (README.parent.parent / "docs" / "quickstart.md").read_text()
    assert "skip the pairing step" in quickstart


def _label_step_script() -> str:
    jobs = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "version-bump.yml").read_text())[
        "jobs"
    ]
    return next(s["run"] for s in jobs["label"]["steps"] if s.get("id") == "pr")


class _Repo:
    """A scratch main branch with merges, tags and bump commits, plus a stub `gh`."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.dir = root / "repo"
        self.dir.mkdir()
        self.prs: dict[str, dict] = {}
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@example.invalid")
        self.git("config", "user.name", "t")
        self.git("commit", "-q", "--allow-empty", "-m", "base")

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.dir), *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    def merge(self, number: int, label: str | None, title: str = "a change") -> None:
        self.git("checkout", "-q", "-b", f"f{number}")
        self.git("commit", "-q", "--allow-empty", "-m", f"feature {number}")
        self.git("checkout", "-q", "main")
        self.git(
            "merge",
            "-q",
            "--no-ff",
            f"f{number}",
            "-m",
            f"Merge pull request #{number}",
            "-m",
            title,
        )
        self.prs[self.git("rev-parse", "HEAD")] = {
            "number": number,
            "merged_at": "2026-12-04T00:00:00Z",
            "base": {"ref": "main"},
            "labels": [{"name": label}] if label else [],
        }

    def bump(self, version: str, covers: str | None) -> None:
        """A bump commit and its tag; covers=None is a bump from before Covers: lines."""
        message = ["-m", f"chore: bump version to {version} [skip ci]"]
        if covers is not None:
            message += ["-m", f"Covers: {covers}"]
        self.git("commit", "-q", "--allow-empty", *message)
        self.git("tag", f"v{version}")

    def run_label_step(self) -> dict[str, str]:
        answers = self.root / "answers.json"
        answers.write_text(json.dumps(self.prs))
        stub = self.root / "bin"
        stub.mkdir(exist_ok=True)
        # `gh api repos/R/commits/SHA/pulls --jq FILTER`: answer from the map through jq.
        (stub / "gh").write_text(
            "#!/bin/bash\n"
            'sha="$(printf "%s" "$2" | sed -n "s#.*/commits/\\([0-9a-f]*\\)/pulls#\\1#p")"\n'
            f'jq -c --arg s "$sha" \'[.[$s] // empty]\' {answers} | jq -r "$4"\n'
        )
        (stub / "gh").chmod(0o755)
        out = self.root / "out"
        out.write_text("")
        env = {
            "PATH": f"{stub}:/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin",
            "HOME": str(self.root),
            "REPO": "o/r",
            "GH_TOKEN": "x",
            "GITHUB_OUTPUT": str(out),
        }
        subprocess.run(
            ["bash", "-c", _label_step_script()],
            cwd=self.dir,
            env=env,
            check=True,
            capture_output=True,
        )
        return dict(line.split("=", 1) for line in out.read_text().splitlines())


def test_the_label_step_bumps_for_every_uncovered_labeled_merge(tmp_path: Path) -> None:
    """A replaced or skipped run is caught up: two labeled merges, one bump."""
    repo = _Repo(tmp_path)
    repo.git("tag", "v1.0.0")
    repo.merge(11, "version:patch")
    repo.merge(12, None)
    repo.merge(13, "version:minor")
    out = repo.run_label_step()
    assert out["type"] == "minor"
    assert sorted(out["numbers"].split()) == ["11", "13"]


def test_a_rerun_after_the_bump_finds_nothing(tmp_path: Path) -> None:
    repo = _Repo(tmp_path)
    repo.git("tag", "v1.0.0")
    repo.merge(11, "version:patch")
    repo.merge(13, "version:minor")
    repo.bump("1.1.0", "#11 #13")
    assert repo.run_label_step() == {"type": "", "numbers": ""}


def test_a_merge_that_landed_before_the_bump_push_is_still_bumped(tmp_path: Path) -> None:
    """Order M11, M12, bump(covers #11): #12 sits before the new tag but is uncovered."""
    repo = _Repo(tmp_path)
    repo.git("tag", "v1.0.0")
    repo.merge(11, "version:minor")
    repo.merge(12, "version:patch")
    repo.bump("1.1.0", "#11")
    assert repo.run_label_step() == {"type": "patch", "numbers": "12"}


def test_with_no_tag_the_recent_merges_are_read(tmp_path: Path) -> None:
    repo = _Repo(tmp_path)
    repo.merge(21, "version:patch")
    repo.merge(22, "version:major")
    out = repo.run_label_step()
    assert out["type"] == "major"
    assert sorted(out["numbers"].split()) == ["21", "22"]


def test_two_bumps_in_a_row_then_a_rerun_find_nothing(tmp_path: Path) -> None:
    repo = _Repo(tmp_path)
    repo.git("tag", "v1.0.0")
    repo.merge(11, "version:minor")
    repo.bump("1.1.0", "#11")
    repo.merge(12, "version:patch")
    repo.bump("1.1.1", "#12")
    assert repo.run_label_step() == {"type": "", "numbers": ""}


def test_covers_11_does_not_cover_1(tmp_path: Path) -> None:
    repo = _Repo(tmp_path)
    repo.git("tag", "v1.0.0")
    repo.merge(1, "version:patch")
    repo.merge(11, "version:patch")
    repo.bump("1.0.1", "#11")
    assert repo.run_label_step() == {"type": "patch", "numbers": "1"}


def test_a_merge_titled_covers_hides_nothing(tmp_path: Path) -> None:
    repo = _Repo(tmp_path)
    repo.git("tag", "v1.0.0")
    repo.merge(12, "version:patch")
    repo.merge(13, None, title="Covers: #12")
    assert repo.run_label_step() == {"type": "patch", "numbers": "12"}


def test_merges_before_an_old_style_tag_are_not_bumped_again(tmp_path: Path) -> None:
    """A tag from before Covers: lines: its merges were bumped, so start at that tag."""
    repo = _Repo(tmp_path)
    repo.git("tag", "v1.0.0")
    repo.merge(5, "version:minor")
    repo.bump("1.1.0", None)
    repo.merge(6, "version:patch")
    assert repo.run_label_step() == {"type": "patch", "numbers": "6"}
