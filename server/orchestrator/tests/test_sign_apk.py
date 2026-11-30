# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the release APK signer (``app/scripts/sign-apk.sh``) and its workflow job.

The script signs outside Gradle with ``zipalign`` and ``apksigner`` from the Android SDK
build-tools, using a keystore the release runner holds. These tests run it against a
throwaway keystore generated in a temp dir and a minimal real APK linked with ``aapt2``,
so no real signing material is ever touched. They skip where the SDK or ``keytool`` is
missing. The workflow checks parse ``release.yml`` only; the real job cannot run here.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "app" / "scripts" / "sign-apk.sh"
RELEASE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "release.yml"
PASSPHRASE = "correct-horse-Battery-staple-7731"


def _sdk() -> Path | None:
    for var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        value = os.environ.get(var)
        if value and (Path(value) / "build-tools").is_dir():
            return Path(value)
    default = Path.home() / "Library" / "Android" / "sdk"
    return default if (default / "build-tools").is_dir() else None


def _newest(directory: Path) -> Path | None:
    entries = sorted(
        (p for p in directory.iterdir() if p.is_dir()) if directory.is_dir() else [],
        key=lambda p: [int(x) if x.isdigit() else 0 for x in re.split(r"[.\-]", p.name)],
    )
    return entries[-1] if entries else None


SDK = _sdk()
BUILD_TOOLS = _newest(SDK / "build-tools") if SDK else None
PLATFORM = _newest(SDK / "platforms") if SDK else None

needs_toolchain = pytest.mark.skipif(
    shutil.which("bash") is None
    or shutil.which("keytool") is None
    or BUILD_TOOLS is None
    or PLATFORM is None
    or not (BUILD_TOOLS / "apksigner").exists(),
    reason="needs bash, keytool, and the Android SDK build-tools and a platform",
)


@pytest.fixture
def stub_apk(tmp_path: Path) -> Path:
    """A minimal real APK (manifest only), unsigned, as Gradle would emit it."""
    assert BUILD_TOOLS is not None and PLATFORM is not None
    manifest = tmp_path / "AndroidManifest.xml"
    manifest.write_text(
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android" '
        'package="com.example.stub"><uses-sdk android:minSdkVersion="26"/>'
        "<application/></manifest>"
    )
    out = tmp_path / "app-release-unsigned.apk"
    subprocess.run(
        [
            str(BUILD_TOOLS / "aapt2"),
            "link",
            "-o",
            str(out),
            "--manifest",
            str(manifest),
            "-I",
            str(PLATFORM / "android.jar"),
        ],
        check=True,
        capture_output=True,
    )
    return out


@pytest.fixture
def keys(tmp_path: Path) -> dict[str, str]:
    """A throwaway keystore, alias, and mode 600 pass file."""
    keystore = tmp_path / "throwaway.jks"
    subprocess.run(
        [
            "keytool",
            "-genkeypair",
            "-keystore",
            str(keystore),
            "-alias",
            "throwaway",
            "-keyalg",
            "RSA",
            "-keysize",
            "2048",
            "-validity",
            "30",
            "-dname",
            "CN=Throwaway Test",
            "-storepass",
            PASSPHRASE,
            "-keypass",
            PASSPHRASE,
        ],
        check=True,
        capture_output=True,
    )
    pass_file = tmp_path / "ks.pass"
    pass_file.write_text(PASSPHRASE + "\n")
    pass_file.chmod(0o600)
    return {
        "SOTTO_ANDROID_KEYSTORE": str(keystore),
        "SOTTO_ANDROID_KEY_ALIAS": "throwaway",
        "SOTTO_ANDROID_KEYSTORE_PASS_FILE": str(pass_file),
    }


def _sign(
    apk: Path, out: Path, env: dict[str, str], summary: Path | None = None
) -> subprocess.CompletedProcess[str]:
    assert SDK is not None
    full = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "ANDROID_HOME": str(SDK)}
    if os.environ.get("JAVA_HOME"):
        full["JAVA_HOME"] = os.environ["JAVA_HOME"]
    full.update(env)
    if shutil.which("keytool"):
        full["PATH"] += os.pathsep + str(Path(shutil.which("keytool") or "").parent)
    if summary is not None:
        full["GITHUB_STEP_SUMMARY"] = str(summary)
    return subprocess.run(
        ["bash", str(SCRIPT), str(apk), str(out)],
        env=full,
        capture_output=True,
        text=True,
    )


@needs_toolchain
def test_signs_and_verifies_with_the_throwaway_key(
    stub_apk: Path, keys: dict[str, str], tmp_path: Path
) -> None:
    out = tmp_path / "sotto-9.9.9.apk"
    summary = tmp_path / "summary.md"
    result = _sign(stub_apk, out, keys, summary)
    assert result.returncode == 0, result.stdout + result.stderr
    assert out.is_file()
    assert BUILD_TOOLS is not None
    verify = subprocess.run(
        [str(BUILD_TOOLS / "apksigner"), "verify", "--print-certs", str(out)],
        capture_output=True,
        text=True,
    )
    assert verify.returncode == 0, verify.stdout + verify.stderr
    digest = re.search(r"SHA-256 digest: ([0-9a-f]{64})", verify.stdout)
    assert digest is not None
    assert digest.group(1) in summary.read_text()
    assert digest.group(1) in result.stdout


@needs_toolchain
def test_the_passphrase_never_appears_in_output(
    stub_apk: Path, keys: dict[str, str], tmp_path: Path
) -> None:
    summary = tmp_path / "summary.md"
    result = _sign(stub_apk, tmp_path / "out.apk", keys, summary)
    assert result.returncode == 0, result.stdout + result.stderr
    for text in (result.stdout, result.stderr, summary.read_text()):
        assert PASSPHRASE not in text


@needs_toolchain
@pytest.mark.parametrize(
    "missing",
    ["SOTTO_ANDROID_KEYSTORE", "SOTTO_ANDROID_KEY_ALIAS", "SOTTO_ANDROID_KEYSTORE_PASS_FILE"],
)
def test_a_missing_release_env_key_fails_naming_it(
    stub_apk: Path, keys: dict[str, str], tmp_path: Path, missing: str
) -> None:
    env = {k: v for k, v in keys.items() if k != missing}
    out = tmp_path / "out.apk"
    result = _sign(stub_apk, out, env)
    assert result.returncode != 0
    assert missing in result.stderr
    assert "release.env" in result.stderr
    assert not out.exists()


@needs_toolchain
def test_check_mode_validates_without_an_apk(keys: dict[str, str], tmp_path: Path) -> None:
    assert SDK is not None
    env = {**os.environ, "ANDROID_HOME": str(SDK), **keys}
    ok = subprocess.run(["bash", str(SCRIPT), "--check"], env=env, capture_output=True, text=True)
    assert ok.returncode == 0, ok.stderr
    assert PASSPHRASE not in ok.stdout + ok.stderr
    Path(keys["SOTTO_ANDROID_KEYSTORE_PASS_FILE"]).chmod(0o644)
    bad = subprocess.run(["bash", str(SCRIPT), "--check"], env=env, capture_output=True, text=True)
    assert bad.returncode != 0
    assert "600" in bad.stderr


@needs_toolchain
def test_a_missing_keystore_file_fails(
    stub_apk: Path, keys: dict[str, str], tmp_path: Path
) -> None:
    keys["SOTTO_ANDROID_KEYSTORE"] = str(tmp_path / "nope.jks")
    result = _sign(stub_apk, tmp_path / "out.apk", keys)
    assert result.returncode != 0
    assert "keystore" in result.stderr.lower()
    assert "nope.jks" in result.stderr


@needs_toolchain
def test_a_missing_pass_file_fails(stub_apk: Path, keys: dict[str, str], tmp_path: Path) -> None:
    keys["SOTTO_ANDROID_KEYSTORE_PASS_FILE"] = str(tmp_path / "gone.pass")
    result = _sign(stub_apk, tmp_path / "out.apk", keys)
    assert result.returncode != 0
    assert "gone.pass" in result.stderr


@needs_toolchain
@pytest.mark.parametrize("mode", [0o644, 0o640, 0o400 | 0o060])
def test_a_pass_file_that_is_not_mode_600_fails(
    stub_apk: Path, keys: dict[str, str], tmp_path: Path, mode: int
) -> None:
    Path(keys["SOTTO_ANDROID_KEYSTORE_PASS_FILE"]).chmod(mode)
    out = tmp_path / "out.apk"
    result = _sign(stub_apk, out, keys)
    assert result.returncode != 0
    assert "600" in result.stderr
    assert PASSPHRASE not in result.stdout + result.stderr
    assert not out.exists()


@needs_toolchain
def test_a_separate_key_pass_file_is_honoured(
    stub_apk: Path, keys: dict[str, str], tmp_path: Path
) -> None:
    key_pass = tmp_path / "key.pass"
    key_pass.write_text(PASSPHRASE + "\n")
    key_pass.chmod(0o600)
    keys["SOTTO_ANDROID_KEY_PASS_FILE"] = str(key_pass)
    result = _sign(stub_apk, tmp_path / "out.apk", keys)
    assert result.returncode == 0, result.stdout + result.stderr
    key_pass.chmod(0o644)
    bad = _sign(stub_apk, tmp_path / "out2.apk", keys)
    assert bad.returncode != 0
    assert "600" in bad.stderr


@needs_toolchain
def test_no_sdk_build_tools_fails_clearly(
    stub_apk: Path, keys: dict[str, str], tmp_path: Path
) -> None:
    empty = tmp_path / "emptysdk"
    (empty / "build-tools").mkdir(parents=True)
    keys["ANDROID_HOME"] = str(empty)
    result = _sign(stub_apk, tmp_path / "out.apk", keys)
    assert result.returncode != 0
    assert "build-tools" in result.stderr


def test_the_script_is_executable_and_uses_file_passwords() -> None:
    assert SCRIPT.is_file()
    assert SCRIPT.stat().st_mode & stat.S_IXUSR
    text = SCRIPT.read_text()
    assert "file:" in text
    assert "pass:" not in text
    assert "env:" not in text


# --- The workflow job -----------------------------------------------------------


@pytest.fixture(scope="module")
def release() -> dict[str, Any]:
    return yaml.safe_load(RELEASE_WORKFLOW.read_text())


def _all_runs(job: dict[str, Any]) -> str:
    return "\n".join(step.get("run", "") for step in job["steps"])


def test_the_apk_job_runs_on_the_release_runner(release: dict[str, Any]) -> None:
    job = release["jobs"]["apk"]
    assert job["runs-on"] == ["self-hosted", "macOS", "sotto-release"]


def test_the_apk_job_signs_outside_gradle_with_the_script(release: dict[str, Any]) -> None:
    script = _all_runs(release["jobs"]["apk"])
    assert "assembleRelease" in script
    assert "--no-daemon" in script
    assert "app/scripts/sign-apk.sh" in script
    assert "sotto-${version}.apk" in script or "sotto-$version.apk" in script


def test_the_apk_job_forwards_only_the_expected_keys(release: dict[str, Any]) -> None:
    script = _all_runs(release["jobs"]["apk"])
    for key in (
        "SOTTO_ANDROID_KEYSTORE",
        "SOTTO_ANDROID_KEY_ALIAS",
        "SOTTO_ANDROID_KEYSTORE_PASS_FILE",
        "SOTTO_ANDROID_KEY_PASS_FILE",
    ):
        assert key in script
    assert "SOTTO_CODESIGN_IDENTITY" not in script


def test_no_secret_reaches_the_apk_job_from_github() -> None:
    assert "${{ secrets." not in RELEASE_WORKFLOW.read_text()


def test_the_apk_job_checks_the_signing_setup_before_the_build(release: dict[str, Any]) -> None:
    script = _all_runs(release["jobs"]["apk"])
    assert "sign-apk.sh --check" in script
    assert script.index("sign-apk.sh --check") < script.index("assembleRelease")


def test_both_jobs_create_the_release_without_racing(release: dict[str, Any]) -> None:
    for name in ("dmg", "apk"):
        script = _all_runs(release["jobs"][name])
        assert "gh release create" in script
        # A lost race must fall back to the release the other job created.
        assert re.search(r"gh release create[^|]*\|\| gh release view", script), name
        assert "--clobber" in script


def test_every_action_is_pinned_to_a_sha(release: dict[str, Any]) -> None:
    for job in release["jobs"].values():
        for step in job["steps"]:
            uses = step.get("uses")
            if uses:
                assert re.search(r"@[0-9a-f]{40}\b", uses), uses
