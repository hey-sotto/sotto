# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Guards for the release pipeline's trust boundaries.

Covers the sherpa model fetch (every download is hash-checked before use) and the shape of
``release.yml`` (least privilege, tag validation, no secret job-wide). Nothing here touches the
network or a real key: the fetch runs against a stub ``curl``, the workflow is only parsed.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "release.yml"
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


# --- release.yml --------------------------------------------------------------------


@pytest.fixture(scope="module")
def wf() -> dict[str, Any]:
    return yaml.safe_load(WORKFLOW.read_text())


def _runs(job: dict[str, Any]) -> str:
    return "\n".join(step.get("run", "") for step in job["steps"])


def test_there_is_no_pull_request_or_push_trigger(wf: dict[str, Any]) -> None:
    triggers = wf[True] if True in wf else wf["on"]
    assert set(triggers) == {"workflow_dispatch"}


def test_build_jobs_are_read_only_and_only_publish_can_write(wf: dict[str, Any]) -> None:
    assert wf["permissions"] == {"contents": "read"}
    for name in ("dmg", "apk"):
        assert "permissions" not in wf["jobs"][name]
        assert not re.search(r"\bgh release", _runs(wf["jobs"][name]))
    publish = wf["jobs"]["publish"]
    assert publish["permissions"] == {"contents": "write"}
    assert set(publish["needs"]) == {"dmg", "apk"}
    assert publish["environment"] == "release"
    assert "--draft" in _runs(publish)
    assert "--verify-tag" in _runs(publish)
    assert "checkout" not in str(publish["steps"])


def test_every_checkout_drops_its_credentials(wf: dict[str, Any]) -> None:
    seen = 0
    for job in wf["jobs"].values():
        for step in job["steps"]:
            if "actions/checkout" in step.get("uses", ""):
                seen += 1
                assert step["with"]["persist-credentials"] is False
    assert seen == 2


def test_each_job_validates_the_tag_first(wf: dict[str, Any]) -> None:
    for name, job in wf["jobs"].items():
        first = job["steps"][0]["run"]
        assert "^v[0-9]+\\.[0-9]+\\.[0-9]+$" in first, name
    for name in ("dmg", "apk"):
        runs = _runs(wf["jobs"][name])
        assert "merge-base --is-ancestor" in runs and "origin/main" in runs
        # the ancestor check comes before any build or signing work
        assert runs.index("merge-base") < runs.index("release.env")
        assert wf["jobs"][name]["if"] == "github.ref == 'refs/heads/main'"


def test_no_secret_goes_job_wide_in_the_dmg_job(wf: dict[str, Any]) -> None:
    job = wf["jobs"]["dmg"]
    loader = next(
        s["run"] for s in job["steps"] if "GITHUB_ENV" in s.get("run", "") and "print" in s["run"]
    )
    printed = loader.split("release-env.sh print", 1)[1].split(">>", 1)[0]
    assert "SOTTO_SIGN_P12" not in printed
    keychain = next(s for s in job["steps"] if "security create-keychain" in s.get("run", ""))
    assert "release-env.sh run SOTTO_SIGN_P12,SOTTO_SIGN_P12_PASSWORD" in keychain["run"]
    assert "if" not in keychain


def test_timeouts_and_concurrency(wf: dict[str, Any]) -> None:
    assert wf["jobs"]["dmg"]["timeout-minutes"] == 60
    assert wf["concurrency"]["group"] == "release-${{ github.event.inputs.tag || github.ref }}"


def test_the_header_describes_the_real_trigger_and_identity_source() -> None:
    head = WORKFLOW.read_text().split("\non:\n", 1)[0]
    head = " ".join(head.replace("#", " ").split())
    assert "version-bump.yml" in head
    assert "run this workflow by hand" in head
    assert "login keychain is never touched" in head
    assert "from the login keychain" not in head
    assert "none of them a secret" not in head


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
    assert "version-bump.yml" in release
    assert "from the login keychain" not in release
    assert "four `SOTTO_*` values are not secret" not in release
    assert "environment" in release and "required reviewer" in release
    assert "Sotto.icns" not in text
    assert "AppIcon.icns" in text
    for word in ("EvalData", "suite_version", "comparison.json"):
        assert word in text
