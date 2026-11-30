# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Guards for the release pipeline's trust boundaries.

Covers the sherpa model fetch (every download is hash-checked before use) and the shape of
``release.yml`` (least privilege, tag validation, no secret job-wide). Nothing here touches the
network or a real key: the fetch runs against a stub ``curl``, the workflow is only parsed.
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


def _code(run: str) -> str:
    """A run script with its comments removed, so a word in a comment cannot satisfy a check."""
    kept = []
    for line in run.splitlines():
        if line.lstrip().startswith("#"):
            continue
        kept.append(re.sub(r"\s#\s.*$", "", line))
    return "\n".join(kept)


def _runs(job: dict[str, Any]) -> str:
    return "\n".join(_code(step.get("run", "")) for step in job["steps"])


def _step_run(job: dict[str, Any], name: str) -> str:
    return next(s["run"] for s in job["steps"] if s.get("name", "").startswith(name))


def test_there_is_no_pull_request_or_push_trigger(wf: dict[str, Any]) -> None:
    triggers = wf[True] if True in wf else wf["on"]
    assert set(triggers) == {"workflow_dispatch"}


def test_build_jobs_are_read_only_and_only_publish_can_write(wf: dict[str, Any]) -> None:
    assert wf["permissions"] == {"contents": "read"}
    for name in ("resolve", "dmg", "apk"):
        assert "permissions" not in wf["jobs"][name]
        assert not re.search(r"\bgh release", _runs(wf["jobs"][name]))
    publish = wf["jobs"]["publish"]
    assert publish["permissions"] == {"contents": "write"}
    assert set(publish["needs"]) == {"resolve", "dmg", "apk"}
    assert publish["environment"] == "release"
    assert "--draft" in _runs(publish)
    assert "gh release create" in _runs(publish)
    assert "checkout" not in str(publish["steps"])


def test_verify_tag_is_in_the_code_not_only_a_comment(wf: dict[str, Any]) -> None:
    create = [ln for ln in _runs(wf["jobs"]["publish"]).splitlines() if "release create" in ln]
    assert create and all("--verify-tag" in ln and "--draft" in ln for ln in create)


def test_every_checkout_drops_its_credentials_and_uses_the_resolved_sha(
    wf: dict[str, Any],
) -> None:
    seen = 0
    for name, job in wf["jobs"].items():
        for step in job["steps"]:
            if "actions/checkout" in step.get("uses", ""):
                seen += 1
                assert step["with"]["persist-credentials"] is False
                if name != "resolve":
                    assert step["with"]["ref"] == "${{ needs.resolve.outputs.sha }}"
    assert seen == 3


def test_every_action_is_pinned_to_a_full_sha(wf: dict[str, Any]) -> None:
    uses = [s["uses"] for j in wf["jobs"].values() for s in j["steps"] if "uses" in s]
    assert len(uses) >= 5
    for ref in uses:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", ref), ref


def test_the_owner_approves_before_anything_signs(wf: dict[str, Any]) -> None:
    resolve = wf["jobs"]["resolve"]
    assert resolve["environment"] == "release"
    assert resolve["if"] == "github.ref == 'refs/heads/main'"
    assert resolve["outputs"]["sha"]
    for name in ("dmg", "apk"):
        job = wf["jobs"][name]
        assert job["needs"] == "resolve"
        assert job["if"] == "github.ref == 'refs/heads/main'"


def test_each_job_validates_the_tag_first(wf: dict[str, Any]) -> None:
    for name, job in wf["jobs"].items():
        first = job["steps"][0]["run"]
        assert "^v[0-9]+\\.[0-9]+\\.[0-9]+$" in first, name


def _git(cwd: Path, *args: str) -> str:
    env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
        "HOME": str(cwd),
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    done = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A scratch repo: main holds v1.2.3 (VERSION 1.2.3), a side branch holds v1.2.4."""
    root = tmp_path / "scratch"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    (root / "VERSION").write_text("1.2.3\n")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "release 1.2.3")
    _git(root, "tag", "v1.2.3")
    _git(root, "update-ref", "refs/remotes/origin/main", "main")
    _git(root, "checkout", "-q", "-b", "side")
    (root / "VERSION").write_text("1.2.4\n")
    _git(root, "commit", "-q", "-am", "side")
    _git(root, "tag", "v1.2.4")
    _git(root, "checkout", "-q", "--detach", "v1.2.3")
    return root


def _run_script(script: str, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    base = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(cwd)}
    return subprocess.run(
        ["bash", "-c", script], cwd=cwd, env={**base, **env}, capture_output=True, text=True
    )


def test_the_tag_check_accepts_only_vx_y_z(wf: dict[str, Any], tmp_path: Path) -> None:
    script = _step_run(wf["jobs"]["resolve"], "Check the tag")
    for tag, ok in (("v1.2.3", True), ("V1.2.3", False), ("v1.2", False), ("main", False)):
        assert (_run_script(script, tmp_path, {"TAG": tag}).returncode == 0) is ok, tag


def _resolve(wf: dict[str, Any], repo: Path, tag: str) -> subprocess.CompletedProcess[str]:
    _git(repo, "checkout", "-q", "--detach", tag)
    out = repo / "gh_output"
    script = _step_run(wf["jobs"]["resolve"], "Resolve the tag")
    result = _run_script(script, repo, {"TAG": tag, "GITHUB_OUTPUT": str(out)})
    if result.returncode == 0:
        assert out.read_text().strip() == f"sha={_git(repo, 'rev-parse', tag)}"
    return result


def test_a_tag_on_main_resolves_to_its_sha(wf: dict[str, Any], repo: Path) -> None:
    assert _resolve(wf, repo, "v1.2.3").returncode == 0


def test_a_tag_on_a_side_branch_is_refused(wf: dict[str, Any], repo: Path) -> None:
    result = _resolve(wf, repo, "v1.2.4")
    assert result.returncode != 0
    assert "ancestor of origin/main" in result.stderr


def test_a_version_that_differs_from_the_tag_is_refused(wf: dict[str, Any], repo: Path) -> None:
    _git(repo, "tag", "v9.9.9", "v1.2.3")
    result = _resolve(wf, repo, "v9.9.9")
    assert result.returncode != 0
    assert "VERSION" in result.stderr


def _stub_gh(tmp_path: Path, body: str) -> dict[str, str]:
    stub = tmp_path / "ghbin"
    stub.mkdir()
    gh = stub / "gh"
    gh.write_text("#!/bin/bash\n" + body)
    gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
    return {"PATH": f"{stub}:/usr/bin:/bin", "GITHUB_REPOSITORY": "o/r"}


_JQ_STUB = (
    # Prints a JSON fixture for the api path and applies the --jq argument with real jq, as gh does.
    'url="$2"; shift 2\n'
    'while [[ $# -gt 0 ]]; do case "$1" in --jq) expr="$2"; shift;; esac; shift; done\n'
    'case "$url" in\n'
    '  *deployment-branch-policies) file="$FIX/policies.json";;\n'
    '  *) file="$FIX/env.json";;\n'
    "esac\n"
    'jq -r "$expr" < "$file"\n'
)

_RULE = {"type": "required_reviewers", "prevent_self_review": False, "reviewers": []}
_ENV_OK = {
    "protection_rules": [_RULE],
    "deployment_branch_policy": {"custom_branch_policies": True},
}
_MAIN = {"branch_policies": [{"type": "branch", "name": "main"}]}


def _env(**changes: Any) -> dict[str, Any]:
    return {**_ENV_OK, **changes}


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq is not installed")
@pytest.mark.parametrize(
    ("env", "policies", "ok", "word"),
    [
        (_ENV_OK, _MAIN, True, ""),
        (_env(protection_rules=[]), _MAIN, False, "required reviewer"),
        (
            _env(protection_rules=[{**_RULE, "prevent_self_review": True}]),
            _MAIN,
            False,
            "Prevent self-review",
        ),
        (
            _env(deployment_branch_policy={"custom_branch_policies": False}),
            _MAIN,
            False,
            "selected branches",
        ),
        (_env(deployment_branch_policy=None), _MAIN, False, "selected branches"),
        (
            _ENV_OK,
            {"branch_policies": [{"type": "branch", "name": n} for n in ("main", "dev")]},
            False,
            "only main",
        ),
        (_ENV_OK, {"branch_policies": []}, False, "only main"),
        (_ENV_OK, {"message": "Not Found"}, False, "could not read"),
        (_ENV_OK, {"branch_policies": [{"type": "tag", "name": "main"}]}, False, "only main"),
        (
            _ENV_OK,
            {"branch_policies": [{"type": "tag", "name": "v*"}, *_MAIN["branch_policies"]]},
            True,
            "",
        ),
    ],
)
def test_the_environment_preflight(
    wf: dict[str, Any],
    tmp_path: Path,
    env: dict[str, Any],
    policies: dict[str, Any],
    ok: bool,
    word: str,
) -> None:
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    (fixtures / "env.json").write_text(json.dumps(env))
    (fixtures / "policies.json").write_text(json.dumps(policies))
    script = _step_run(wf["jobs"]["resolve"], "Check the release environment")
    stub_env = _stub_gh(tmp_path, _JQ_STUB)
    stub_env["PATH"] += ":/usr/local/bin:/opt/homebrew/bin"
    stub_env["FIX"] = str(fixtures)
    result = _run_script(script, tmp_path, stub_env)
    assert (result.returncode == 0) is ok, result.stderr
    assert word in result.stderr


def test_the_preflight_fails_closed_when_the_token_cannot_read_it(
    wf: dict[str, Any], tmp_path: Path
) -> None:
    script = _step_run(wf["jobs"]["resolve"], "Check the release environment")
    result = _run_script(script, tmp_path, _stub_gh(tmp_path, "exit 1\n"))
    assert result.returncode != 0
    assert "Check it by hand" in result.stderr


def _publish(
    wf: dict[str, Any], tmp_path: Path, view: str, tag_sha: str = "abc123"
) -> tuple[int, str, str]:
    """Run the publish step against a stub gh; `view` is the stub body for `release view`.

    The stub answers the tag's commit lookup with `tag_sha`; the pinned SHA is `abc123`.
    """
    script = _step_run(wf["jobs"]["publish"], "Create or fill")
    log = tmp_path / "calls"
    body = (
        'echo "$*" >> "$LOG"\n'
        'if [[ "$1" == "api" ]]; then echo "$TAG_SHA"; fi\n'
        'if [[ "$1 $2" == "release view" ]]; then\n' + view + "fi\n"
    )
    env = _stub_gh(tmp_path, body)
    env.update({"LOG": str(log), "TAG": "v1.2.3", "SHA": "abc123", "TAG_SHA": tag_sha})
    result = _run_script(script, tmp_path, env)
    return result.returncode, result.stderr, log.read_text() if log.exists() else ""


def test_publish_never_touches_a_published_release(wf: dict[str, Any], tmp_path: Path) -> None:
    code, err, calls = _publish(wf, tmp_path, "echo false; exit 0\n")
    assert code != 0 and "already published" in err
    assert "upload" not in calls and "create" not in calls


def test_publish_fills_an_existing_draft_and_creates_none(
    wf: dict[str, Any], tmp_path: Path
) -> None:
    code, _, calls = _publish(wf, tmp_path, "echo true; exit 0\n")
    assert code == 0
    assert "release upload v1.2.3" in calls and "release create" not in calls


def test_publish_creates_a_draft_only_when_no_release_exists(
    wf: dict[str, Any], tmp_path: Path
) -> None:
    code, _, calls = _publish(wf, tmp_path, 'echo "release not found" >&2; exit 1\n')
    assert code == 0
    assert "release create v1.2.3 --draft --verify-tag" in calls
    assert "release upload v1.2.3" in calls


def test_publish_refuses_a_tag_that_moved_since_the_build(
    wf: dict[str, Any], tmp_path: Path
) -> None:
    code, err, calls = _publish(wf, tmp_path, "echo true; exit 0\n", tag_sha="def456")
    assert code != 0 and "moved" in err
    assert "release" not in calls.replace("api repos/o/r/commits", "")


def test_publish_gets_the_pinned_sha_from_resolve(wf: dict[str, Any]) -> None:
    job = wf["jobs"]["publish"]
    step = next(s for s in job["steps"] if s.get("name", "").startswith("Create or fill"))
    assert step["env"]["SHA"] == "${{ needs.resolve.outputs.sha }}"


def test_publish_fails_closed_on_any_other_view_error(wf: dict[str, Any], tmp_path: Path) -> None:
    code, _, calls = _publish(wf, tmp_path, 'echo "HTTP 502" >&2; exit 1\n')
    assert code != 0
    assert "create" not in calls and "upload" not in calls


def _printed(job: dict[str, Any]) -> str:
    loader = next(
        _code(s["run"])
        for s in job["steps"]
        if "GITHUB_ENV" in s.get("run", "") and "release-env.sh print" in s["run"]
    )
    return loader.split("release-env.sh print", 1)[1].split(">>", 1)[0]


def test_no_secret_goes_job_wide_in_either_build_job(wf: dict[str, Any]) -> None:
    for name in ("dmg", "apk"):
        printed = _printed(wf["jobs"][name])
        for secret in ("SOTTO_SIGN_P12", "KEYSTORE", "PASS", "PASSWORD"):
            assert secret not in printed, (name, secret)
    keychain = next(
        s for s in wf["jobs"]["dmg"]["steps"] if "security create-keychain" in s.get("run", "")
    )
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
    assert "not a security boundary" in head
    assert "release.yml@refs/heads/main" in head
    assert "Prevent self-review" in head
    assert "environment secret" in head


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
    assert "not a security boundary" in release
    assert "release.yml@refs/heads/main" in release
    assert "Prevent self-review" in release
    assert "gh secret set RELEASE_ENV_READ_TOKEN --env release" in release
    assert "environment secret" in release
    assert "approve twice" in release
    assert "Sotto.icns" not in text
    assert "AppIcon.icns" in text
    for word in ("EvalData", "suite_version", "comparison.json"):
        assert word in text


# --- the update feed wiring ----------------------------------------------------------

FEED_KEY = "SOTTO_UPDATE_FEED_URL"
PUBKEY_KEY = "SOTTO_UPDATE_PUBLIC_KEY"
DOCUMENTED_FEED = "https://sotto.doyled-it.com/appcast.xml"


def test_the_dmg_job_forwards_the_feed_url_and_the_public_key(wf: dict[str, Any]) -> None:
    printed = _printed(wf["jobs"]["dmg"])
    assert FEED_KEY in printed
    assert PUBKEY_KEY in printed


def test_the_dmg_job_checks_the_feed_before_it_builds(wf: dict[str, Any]) -> None:
    steps = wf["jobs"]["dmg"]["steps"]
    names = [s.get("name", "") for s in steps]
    check = next(
        i for i, s in enumerate(steps) if s.get("name", "").startswith("Check the update feed")
    )
    build = next(i for i, n in enumerate(names) if n.startswith("Build, sign"))
    assert check < build
    code = _code(steps[check]["run"])
    assert PUBKEY_KEY in code
    assert "https://" in code
    assert "::error::" in code


def test_the_workflow_never_defaults_a_feed_url(wf: dict[str, Any]) -> None:
    text = WORKFLOW.read_text()
    assert "sotto.doyled-it.com" not in text
    assert "appcast.xml" not in _runs(wf["jobs"]["dmg"])


def test_the_documented_feed_url_is_https_and_names_the_workflow_key() -> None:
    text = README.read_text()
    assert f"{FEED_KEY}={DOCUMENTED_FEED}" in text
    assert DOCUMENTED_FEED.startswith("https://")
    assert "docs/appcast.xml" in text
    assert PUBKEY_KEY in text.split("#### Automated releases (CI)", 1)[1]


def test_the_feed_check_runs_the_real_script(wf: dict[str, Any], tmp_path: Path) -> None:
    steps = wf["jobs"]["dmg"]["steps"]
    run = next(s["run"] for s in steps if s.get("name", "").startswith("Check the update feed"))
    cases = [
        ({FEED_KEY: DOCUMENTED_FEED, PUBKEY_KEY: "abc="}, 0),
        ({FEED_KEY: DOCUMENTED_FEED}, 1),
        ({PUBKEY_KEY: "abc="}, 1),
        ({FEED_KEY: "http://example.com/appcast.xml", PUBKEY_KEY: "abc="}, 1),
        ({}, 1),
    ]
    for env, status in cases:
        done = subprocess.run(
            ["bash", "-c", run],
            env={"PATH": "/usr/bin:/bin", **env},
            capture_output=True,
            text=True,
        )
        assert done.returncode == status, (env, done.stderr)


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
        "RELEASE_ENV_READ_TOKEN",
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
    assert "repository visibility" in f
    assert "public assets repository" in f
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
