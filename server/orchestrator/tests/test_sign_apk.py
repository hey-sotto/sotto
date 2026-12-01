# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the release APK signer (``app/scripts/sign-apk.sh``) and its workflow job.

The script signs outside Gradle with ``zipalign`` and ``apksigner`` from the Android SDK
build-tools, using a keystore the release runner holds. These tests run it against a
throwaway keystore generated in a temp dir and a minimal real APK linked with ``aapt2``,
so no real signing material is ever touched. Those skip where the SDK or ``keytool`` is
missing. The failure paths and the argument order run everywhere against stub build-tools
(shell scripts that log their argv). The workflow checks parse ``release.yml`` only; the real
job cannot run here.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = Path(os.environ.get("SIGN_APK_SCRIPT") or REPO_ROOT / "app" / "scripts" / "sign-apk.sh")
RELEASE_ENV = REPO_ROOT / "scripts" / "release-env.sh"
FETCH_WAKE = REPO_ROOT / "app" / "scripts" / "fetch-wake-models.sh"
WAKE_LIST = REPO_ROOT / "app" / "wakeword-models.sha256"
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
    assert BUILD_TOOLS is not None
    full = {
        "PATH": "/usr/bin:/bin",
        "ANDROID_HOME": str(SDK),
        "SOTTO_ANDROID_BUILD_TOOLS": BUILD_TOOLS.name,
    }
    if os.environ.get("JAVA_HOME"):
        full["JAVA_HOME"] = os.environ["JAVA_HOME"]
    elif shutil.which("keytool"):
        full["JAVA_HOME"] = str(Path(shutil.which("keytool") or "").resolve().parent.parent)
    full.update(env)
    if summary is not None:
        full["GITHUB_STEP_SUMMARY"] = str(summary)
    return subprocess.run(
        ["bash", str(SCRIPT), "--sha256", _sha(apk), str(apk), str(out)],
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


# --- Stub build-tools: run in every gate, no SDK needed -------------------------

STUB_ZIPALIGN = """#!/bin/bash
# Logs argv. With no arguments it prints the usage text and exits 2, like the real tool.
if [[ $# -eq 0 ]]; then
    echo "Zip alignment utility"
    echo "  zipalign [-f] [-p] [-v] [-c] <align> infile.zip [outfile.zip]"
    if [[ "${STUB_ZIPALIGN_P:-0}" == 1 ]]; then echo "  -P <pagesize_kb> : page size"; fi
    exit 2
fi
echo "zipalign $*" >> "$STUB_LOG"
if [[ "$1" == "-c" ]]; then exit 0; fi
for last; do :; done
cp "${@: -2:1}" "$last"
"""

STUB_APKSIGNER = """#!/bin/bash
echo "apksigner $*" >> "$STUB_LOG"
if [[ "$1" == "sign" ]]; then
    while [[ $# -gt 0 ]]; do
        if [[ "$1" == "--out" ]]; then cp "${@: -1}" "$2"; fi
        shift
    done
    exit 0
fi
if [[ "${STUB_VERIFY_FAIL:-0}" == 1 ]]; then echo "DOES NOT VERIFY" >&2; exit 1; fi
echo "Verifies"
echo "Signer #1 certificate SHA-256 digest: $(printf 'ab%.0s' {1..32})"
"""


def _make_stub_sdk(root: Path, versions: tuple[str, ...] = ("35.0.0",)) -> Path:
    sdk = root / "stubsdk"
    for version in versions:
        tools = sdk / "build-tools" / version
        tools.mkdir(parents=True)
        for name, body in (("zipalign", STUB_ZIPALIGN), ("apksigner", STUB_APKSIGNER)):
            (tools / name).write_text(body)
            (tools / name).chmod(0o755)
    return sdk


def _stub_java(root: Path, major: str = "17") -> Path:
    """A stub JDK: JAVA_HOME with bin/java and bin/keytool that print a version line."""
    home = root / f"stubjdk{major}"
    bin_dir = home / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name in ("java", "keytool"):
        tool = bin_dir / name
        tool.write_text(f"#!/bin/bash\necho 'openjdk version \"{major}.0.9\" 2024-10-15' >&2\n")
        tool.chmod(0o755)
    return home


@pytest.fixture
def stub(tmp_path: Path) -> dict[str, Any]:
    """A stub SDK and JDK 17, a pass file and a keystore placeholder, all throwaway."""
    sdk = _make_stub_sdk(tmp_path)
    keystore = tmp_path / "stub.jks"
    keystore.write_bytes(b"not a real keystore")
    pass_file = tmp_path / "stub.pass"
    pass_file.write_text(PASSPHRASE + "\n")
    pass_file.chmod(0o600)
    unsigned = tmp_path / "unsigned.apk"
    unsigned.write_bytes(b"unsigned apk bytes")
    log = tmp_path / "argv.log"
    return {
        "unsigned": unsigned,
        "log": log,
        "tmp": tmp_path,
        "env": {
            "PATH": "/usr/bin:/bin",
            "JAVA_HOME": str(_stub_java(tmp_path)),
            "ANDROID_HOME": str(sdk),
            "STUB_LOG": str(log),
            "SOTTO_ANDROID_KEYSTORE": str(keystore),
            "SOTTO_ANDROID_KEY_ALIAS": "stub",
            "SOTTO_ANDROID_KEYSTORE_PASS_FILE": str(pass_file),
        },
    }


def _run(
    args: list[str], env: dict[str, str], script: Path = SCRIPT
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", str(script), *args], env=env, capture_output=True, text=True)


def _sha(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def _stub_sign(stub: dict[str, Any], **overrides: str) -> subprocess.CompletedProcess[str]:
    env = {**stub["env"], **overrides}
    unsigned = stub["unsigned"]
    return _run(
        ["--sha256", _sha(unsigned), str(unsigned), str(stub["tmp"] / "out" / "sotto.apk")], env
    )


@pytest.mark.parametrize(
    "missing",
    ["SOTTO_ANDROID_KEYSTORE", "SOTTO_ANDROID_KEY_ALIAS", "SOTTO_ANDROID_KEYSTORE_PASS_FILE"],
)
def test_a_missing_release_env_key_fails_naming_it(stub: dict[str, Any], missing: str) -> None:
    env = {k: v for k, v in stub["env"].items() if k != missing}
    result = _run(
        ["--sha256", _sha(stub["unsigned"]), str(stub["unsigned"]), str(stub["tmp"] / "out.apk")],
        env,
    )
    assert result.returncode != 0
    assert missing in result.stderr
    assert "release.env" in result.stderr
    assert not (stub["tmp"] / "out.apk").exists()


def test_check_mode_validates_without_an_apk(stub: dict[str, Any]) -> None:
    # The env is built from the stub base only, so a developer's own SOTTO_ANDROID_* never leaks in.
    ok = _run(["--check"], stub["env"])
    assert ok.returncode == 0, ok.stderr
    assert PASSPHRASE not in ok.stdout + ok.stderr
    Path(stub["env"]["SOTTO_ANDROID_KEYSTORE_PASS_FILE"]).chmod(0o644)
    bad = _run(["--check"], stub["env"])
    assert bad.returncode != 0
    assert "600" in bad.stderr


def test_check_mode_needs_jdk_17(stub: dict[str, Any]) -> None:
    env = {**stub["env"], "JAVA_HOME": str(_stub_java(stub["tmp"], "11"))}
    result = _run(["--check"], env)
    assert result.returncode != 0
    assert "JDK 17" in result.stderr
    assert "JAVA_HOME" in result.stderr


def test_a_matching_sha256_lets_the_signing_proceed(stub: dict[str, Any]) -> None:
    out = stub["tmp"] / "out" / "sotto.apk"
    result = _run(
        ["--sha256", _sha(stub["unsigned"]), str(stub["unsigned"]), str(out)], stub["env"]
    )
    assert result.returncode == 0, result.stderr
    assert out.exists()


def test_a_wrong_sha256_fails_before_any_tool_or_key_is_touched(stub: dict[str, Any]) -> None:
    # Signing keys are missing too: the hash is checked before the environment is read.
    env = {k: v for k, v in stub["env"].items() if not k.startswith("SOTTO_ANDROID")}
    out = stub["tmp"] / "out.apk"
    result = _run(["--sha256", "0" * 64, str(stub["unsigned"]), str(out)], env)
    assert result.returncode != 0
    assert "sha256" in result.stderr
    assert "SOTTO_ANDROID" not in result.stderr
    assert not out.exists()
    assert not stub["log"].exists(), "no build tool ran"


def test_a_malformed_sha256_is_refused(stub: dict[str, Any]) -> None:
    result = _run(
        ["--sha256", "abc", str(stub["unsigned"]), str(stub["tmp"] / "o.apk")], stub["env"]
    )
    assert result.returncode != 0
    assert "sha256" in result.stderr


def test_signing_runs_no_build_tool(stub: dict[str, Any]) -> None:
    # Failing stand-ins for every build tool: the signer must reach none of them.
    bad = stub["tmp"] / "badbin"
    bad.mkdir()
    for name in (
        "gradle",
        "gradlew",
        "python",
        "python3",
        "npm",
        "npx",
        "uv",
        "pip",
        "cargo",
        "swift",
    ):
        (bad / name).write_text("#!/bin/bash\necho forbidden >&2\nexit 99\n")
        (bad / name).chmod(0o755)
    env = {**stub["env"], "PATH": f"{bad}:{stub['env']['PATH']}"}
    assert _run(["--check"], env).returncode == 0
    out = stub["tmp"] / "out" / "sotto.apk"
    result = _run(["--sha256", _sha(stub["unsigned"]), str(stub["unsigned"]), str(out)], env)
    assert result.returncode == 0, result.stderr
    assert "forbidden" not in result.stderr


def test_the_script_names_only_signing_tools() -> None:
    code = "\n".join(
        line for line in SCRIPT.read_text().splitlines() if not line.lstrip().startswith("#")
    )
    for tool in ("gradle", "python", "npm ", "npx", "uv ", "cargo", "java -version"):
        assert tool not in code, tool


def test_a_missing_keystore_file_fails(stub: dict[str, Any]) -> None:
    result = _stub_sign(stub, SOTTO_ANDROID_KEYSTORE=str(stub["tmp"] / "nope.jks"))
    assert result.returncode != 0
    assert "keystore" in result.stderr.lower()
    assert "nope.jks" in result.stderr


def test_a_missing_pass_file_fails(stub: dict[str, Any]) -> None:
    result = _stub_sign(stub, SOTTO_ANDROID_KEYSTORE_PASS_FILE=str(stub["tmp"] / "gone.pass"))
    assert result.returncode != 0
    assert "gone.pass" in result.stderr


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o400 | 0o060])
def test_a_pass_file_that_is_not_mode_600_fails(stub: dict[str, Any], mode: int) -> None:
    Path(stub["env"]["SOTTO_ANDROID_KEYSTORE_PASS_FILE"]).chmod(mode)
    result = _stub_sign(stub)
    assert result.returncode != 0
    assert "600" in result.stderr
    assert PASSPHRASE not in result.stdout + result.stderr
    assert not (stub["tmp"] / "out" / "sotto.apk").exists()


def test_a_mode_600_pass_file_is_accepted_whatever_stat_flavour(stub: dict[str, Any]) -> None:
    # Regression for GNU stat, where `stat -f` is --file-system and the mode read as garbage.
    assert _run(["--check"], stub["env"]).returncode == 0


def test_a_symlinked_pass_file_is_rejected_clearly(stub: dict[str, Any]) -> None:
    link = stub["tmp"] / "link.pass"
    link.symlink_to(stub["env"]["SOTTO_ANDROID_KEYSTORE_PASS_FILE"])
    result = _stub_sign(stub, SOTTO_ANDROID_KEYSTORE_PASS_FILE=str(link))
    assert result.returncode != 0
    assert "symlink" in result.stderr
    assert "chmod" not in result.stderr


def test_a_separate_key_pass_file_is_honoured(stub: dict[str, Any]) -> None:
    key_pass = stub["tmp"] / "key.pass"
    key_pass.write_text(PASSPHRASE + "\n")
    key_pass.chmod(0o600)
    result = _stub_sign(stub, SOTTO_ANDROID_KEY_PASS_FILE=str(key_pass))
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"--key-pass file:{key_pass}" in stub["log"].read_text()
    key_pass.chmod(0o644)
    bad = _stub_sign(stub, SOTTO_ANDROID_KEY_PASS_FILE=str(key_pass))
    assert bad.returncode != 0
    assert "600" in bad.stderr


def test_no_sdk_build_tools_fails_clearly(stub: dict[str, Any]) -> None:
    empty = stub["tmp"] / "emptysdk"
    (empty / "build-tools").mkdir(parents=True)
    result = _stub_sign(stub, ANDROID_HOME=str(empty))
    assert result.returncode != 0
    assert "build-tools" in result.stderr


def test_a_failed_verify_exits_nonzero_and_leaves_no_output(stub: dict[str, Any]) -> None:
    result = _stub_sign(stub, STUB_VERIFY_FAIL="1")
    assert result.returncode != 0
    assert not (stub["tmp"] / "out" / "sotto.apk").exists()


def test_the_passphrase_never_reaches_a_command_line(stub: dict[str, Any]) -> None:
    result = _stub_sign(stub)
    assert result.returncode == 0, result.stdout + result.stderr
    log = stub["log"].read_text()
    assert PASSPHRASE not in log + result.stdout + result.stderr
    assert "--ks-pass file:" in log
    assert "pass:" not in log.replace("pass file:", "").replace("-pass file:", "")


def test_zipalign_runs_before_apksigner_signs(stub: dict[str, Any]) -> None:
    result = _stub_sign(stub)
    assert result.returncode == 0, result.stdout + result.stderr
    lines = stub["log"].read_text().splitlines()
    first_align = next(i for i, line in enumerate(lines) if line.startswith("zipalign"))
    sign = next(i for i, line in enumerate(lines) if line.startswith("apksigner sign"))
    verify = next(i for i, line in enumerate(lines) if line.startswith("apksigner verify"))
    assert first_align < sign < verify


@pytest.mark.parametrize(
    ("supports_p", "expected"),
    [("1", "-f -P 16 4"), ("0", "-f -p 4")],
)
def test_16kb_alignment_is_chosen_when_the_usage_lists_it(
    stub: dict[str, Any], supports_p: str, expected: str
) -> None:
    # zipalign with no arguments exits nonzero; the choice must still follow its usage text.
    result = _stub_sign(stub, STUB_ZIPALIGN_P=supports_p)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"zipalign {expected}" in stub["log"].read_text()


def test_the_pinned_build_tools_are_used_not_the_newest_directory(stub: dict[str, Any]) -> None:
    sdk = _make_stub_sdk(stub["tmp"] / "multi", ("34.0.0", "35.0.0", "99.0.0"))
    check = _run(["--check"], {**stub["env"], "ANDROID_HOME": str(sdk)})
    assert check.returncode == 0, check.stderr
    assert "build-tools/35.0.0)" in check.stdout


def test_a_planted_newer_build_tools_directory_is_never_run(stub: dict[str, Any]) -> None:
    sdk = _make_stub_sdk(stub["tmp"] / "planted", ("35.0.0", "99.0.0"))
    planted = sdk / "build-tools" / "99.0.0" / "apksigner"
    planted.write_text("#!/bin/bash\necho PLANTED >&2\nexit 77\n")
    result = _stub_sign(stub, ANDROID_HOME=str(sdk))
    assert result.returncode == 0, result.stderr
    assert "PLANTED" not in result.stdout + result.stderr


def test_the_build_tools_version_can_be_chosen_by_a_validated_variable(
    stub: dict[str, Any],
) -> None:
    sdk = _make_stub_sdk(stub["tmp"] / "chosen", ("34.0.0", "35.0.0"))
    ok = _run(
        ["--check"],
        {**stub["env"], "ANDROID_HOME": str(sdk), "SOTTO_ANDROID_BUILD_TOOLS": "34.0.0"},
    )
    assert ok.returncode == 0, ok.stderr
    assert "build-tools/34.0.0)" in ok.stdout
    for bad in ("../x", "34", "latest", "35.0.0/../.."):
        result = _run(
            ["--check"], {**stub["env"], "ANDROID_HOME": str(sdk), "SOTTO_ANDROID_BUILD_TOOLS": bad}
        )
        assert result.returncode != 0, bad
        assert "SOTTO_ANDROID_BUILD_TOOLS" in result.stderr


def test_a_missing_pinned_version_fails_naming_it(stub: dict[str, Any]) -> None:
    sdk = _make_stub_sdk(stub["tmp"] / "other", ("36.0.0",))
    result = _run(["--check"], {**stub["env"], "ANDROID_HOME": str(sdk)})
    assert result.returncode != 0
    assert "35.0.0" in result.stderr


# --- Hash required, copy first, fixed PATH ------------------------------------


def test_an_ops_style_call_without_sha256_fails(stub: dict[str, Any]) -> None:
    out = stub["tmp"] / "out.apk"
    result = _run([str(stub["unsigned"]), str(out)], stub["env"])
    assert result.returncode != 0
    assert "--sha256" in result.stderr
    assert not out.exists()
    assert not stub["log"].exists(), "no tool ran"


def test_allow_unhashed_is_the_explicit_local_escape(stub: dict[str, Any]) -> None:
    out = stub["tmp"] / "out" / "sotto.apk"
    result = _run(["--allow-unhashed", str(stub["unsigned"]), str(out)], stub["env"])
    assert result.returncode == 0, result.stderr
    assert out.exists()


def test_the_release_workflow_never_passes_allow_unhashed_and_passes_the_hash(
    release: dict[str, Any],
) -> None:
    script = _all_runs(release["jobs"]["apk"])
    assert "--allow-unhashed" not in script
    assert "sign-apk.sh --sha256" in script


def test_the_input_is_copied_before_it_is_hashed_and_only_the_copy_is_signed(
    stub: dict[str, Any],
) -> None:
    # A zipalign that swaps the original after the hash check passed: the signed bytes must be
    # the ones that were hashed.
    sdk = Path(stub["env"]["ANDROID_HOME"])
    zipalign = sdk / "build-tools" / "35.0.0" / "zipalign"
    original = stub["unsigned"]
    zipalign.write_text(
        STUB_ZIPALIGN.replace(
            'echo "zipalign $*" >> "$STUB_LOG"',
            f'echo "zipalign $*" >> "$STUB_LOG"\nprintf evil > "{original}"',
        )
    )
    good = original.read_bytes()
    result = _stub_sign(stub)
    assert result.returncode == 0, result.stderr
    assert (stub["tmp"] / "out" / "sotto.apk").read_bytes() == good
    assert str(original) not in " ".join(
        line for line in stub["log"].read_text().splitlines() if line.startswith("zipalign -f")
    )


def test_a_planted_tool_on_path_is_never_run(stub: dict[str, Any]) -> None:
    planted = stub["tmp"] / "planted-bin"
    planted.mkdir()
    for name in ("shasum", "cp", "mktemp", "stat", "cut"):
        (planted / name).write_text("#!/bin/bash\necho PLANTED >&2\nexit 77\n")
        (planted / name).chmod(0o755)
    env = {**stub["env"], "PATH": f"{planted}:/usr/bin:/bin"}
    unsigned = stub["unsigned"]
    result = _run(
        ["--sha256", _sha(unsigned), str(unsigned), str(stub["tmp"] / "out" / "sotto.apk")], env
    )
    assert result.returncode == 0, result.stderr
    assert "PLANTED" not in result.stdout + result.stderr


def test_the_script_starts_with_an_absolute_shebang_and_fixes_path() -> None:
    text = SCRIPT.read_text()
    assert text.startswith("#!/bin/bash\n")
    assert 'PATH="/usr/bin:/bin:/usr/sbin:/sbin"' in text


# --- Real toolchain: skipped where there is no SDK or keytool -------------------


@needs_toolchain
def test_16kb_alignment_survives_signing_for_stored_native_libs(
    stub_apk: Path, keys: dict[str, str], tmp_path: Path
) -> None:
    assert BUILD_TOOLS is not None
    usage = subprocess.run([str(BUILD_TOOLS / "zipalign")], capture_output=True, text=True)
    if "-P <pagesize_kb>" not in usage.stdout + usage.stderr:
        pytest.skip("this zipalign has no -P flag")
    with_lib = tmp_path / "with-lib-unsigned.apk"
    shutil.copy(stub_apk, with_lib)
    with zipfile.ZipFile(with_lib, "a") as apk:
        # Padding first, so the library does not land on a 16 KB boundary by luck.
        pad = zipfile.ZipInfo("assets/pad.bin")
        pad.compress_type = zipfile.ZIP_STORED
        apk.writestr(pad, b"\0" * 1000)
        info = zipfile.ZipInfo("lib/arm64-v8a/libstub.so")
        info.compress_type = zipfile.ZIP_STORED
        apk.writestr(info, b"\x7fELF" + b"\0" * 5000)
    out = tmp_path / "sotto-aligned.apk"
    result = _sign(with_lib, out, keys)
    assert result.returncode == 0, result.stdout + result.stderr
    check = subprocess.run(
        [str(BUILD_TOOLS / "zipalign"), "-c", "-P", "16", "4", str(out)],
        capture_output=True,
        text=True,
    )
    assert check.returncode == 0, check.stdout + check.stderr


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


SIGNING_KEYS = (
    "SOTTO_ANDROID_KEYSTORE",
    "SOTTO_ANDROID_KEY_ALIAS",
    "SOTTO_ANDROID_KEYSTORE_PASS_FILE",
    "SOTTO_ANDROID_KEY_PASS_FILE",
)


def _step(job: dict[str, Any], fragment: str) -> dict[str, Any]:
    return next(step for step in job["steps"] if fragment in step.get("run", ""))


def test_the_apk_job_forwards_only_the_expected_keys(release: dict[str, Any]) -> None:
    script = _all_runs(release["jobs"]["apk"])
    for key in SIGNING_KEYS:
        assert key in script
    assert "SOTTO_CODESIGN_IDENTITY" not in script


def test_signing_keys_are_not_job_wide(release: dict[str, Any]) -> None:
    # Gradle, the cargo build and the model fetch must never see the keystore or pass paths.
    job = release["jobs"]["apk"]
    loader = _step(job, "GITHUB_ENV")["run"]
    forwarded = " ".join(
        line for line in loader.replace("\\\n", " ").splitlines() if "release-env.sh print" in line
    )
    for key in SIGNING_KEYS:
        assert key not in forwarded
    for key in ("ANDROID_HOME", "ANDROID_SDK_ROOT", "JAVA_HOME", "ANDROID_NDK_HOME"):
        assert key in loader
    assert "OWW" not in loader
    for fragment in ("sign-apk.sh --check", 'sign-apk.sh --sha256 "$sha"'):
        step = _step(job, fragment)["run"]
        assert "release-env.sh run" in step
        for key in SIGNING_KEYS:
            assert key in step
    assert "env" not in job
    assert all(
        "env" not in step or "SOTTO_ANDROID" not in str(step["env"]) for step in job["steps"]
    )


def test_the_dmg_job_reads_release_env_with_the_hardened_parser(release: dict[str, Any]) -> None:
    script = _all_runs(release["jobs"]["dmg"])
    assert "scripts/release-env.sh print" in script
    assert "read -r key value" not in script


def test_the_wrapper_is_checked_by_hash_before_gradle(release: dict[str, Any]) -> None:
    script = _all_runs(release["jobs"]["apk"])
    jar = REPO_ROOT / "app" / "gradle" / "wrapper" / "gradle-wrapper.jar"
    import hashlib

    digest = hashlib.sha256(jar.read_bytes()).hexdigest()
    assert digest in script
    assert script.index(digest) < script.index("./gradlew")


def test_the_gradle_distribution_is_pinned_by_hash() -> None:
    props = (REPO_ROOT / "app" / "gradle" / "wrapper" / "gradle-wrapper.properties").read_text()
    assert re.search(r"^distributionSha256Sum=[0-9a-f]{64}$", props, re.M)
    assert "gradle-8.13-bin.zip" in props


def test_the_wake_models_are_fetched_before_the_build(release: dict[str, Any]) -> None:
    job = release["jobs"]["apk"]
    script = _all_runs(job)
    assert "fetch-wake-models.sh" in script
    assert script.index("fetch-wake-models.sh") < script.index("assembleRelease")
    step = _step(job, "fetch-wake-models.sh")
    assert step["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert "OWW_DIR" not in RELEASE_WORKFLOW.read_text()


def test_the_workflow_comments_mention_the_apk() -> None:
    head = RELEASE_WORKFLOW.read_text().split("\non:\n", 1)[0]
    assert "Android" in head
    assert "SOTTO_ANDROID_" in head
    assert "four SOTTO_* values" not in head


# --- release-env.sh: the shared release.env reader --------------------------------


def _release_env(tmp_path: Path, content: bytes, *args: str) -> subprocess.CompletedProcess[str]:
    env_file = tmp_path / "release.env"
    env_file.write_bytes(content)
    env = {"PATH": "/usr/bin:/bin", "SOTTO_RELEASE_ENV": str(env_file)}
    return subprocess.run(
        ["bash", str(RELEASE_ENV), *args], env=env, capture_output=True, text=True
    )


def test_release_env_strips_quotes_cr_and_export_and_keeps_an_unterminated_last_line(
    tmp_path: Path,
) -> None:
    content = b"A=\"/x y.jks\"\r\nexport B='single'\r\nC=a=b=c\nIGNORED=nope\n# comment\nD=last"
    result = _release_env(tmp_path, content, "print", "A", "B", "C", "D")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["A=/x y.jks", "B=single", "C=a=b=c", "D=last"]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (b"A=b=\n", "A=b="),
        (b'A="q"  \n', "A=q"),
        (b"  A=x\n", "A=x"),
        (b"\tA=x\n", "A=x"),
        (b"A=x   \n", "A=x"),
        (b"A =  x  \n", "A=x"),
        (b'A= "a b" \n', "A=a b"),
        (b"  export A=x\n", "A=x"),
        (b"A=\n", "A="),
    ],
)
def test_release_env_trims_whitespace_and_keeps_a_trailing_equals(
    tmp_path: Path, line: bytes, expected: str
) -> None:
    result = _release_env(tmp_path, line, "print", "A")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [expected]


def test_release_env_returns_only_the_named_keys(tmp_path: Path) -> None:
    result = _release_env(tmp_path, b"A=1\nSECRET=2\n", "print", "A")
    assert result.stdout == "A=1\n"


def test_release_env_run_sets_just_those_keys_for_the_command(tmp_path: Path) -> None:
    content = b'A="1"\r\nB=2\n'
    result = _release_env(tmp_path, content, "run", "A", "--", "/usr/bin/env")
    assert result.returncode == 0, result.stderr
    assert "A=1" in result.stdout.splitlines()
    assert not any(line.startswith("B=") for line in result.stdout.splitlines())


def test_release_env_fails_when_the_file_is_missing(tmp_path: Path) -> None:
    env = {"PATH": "/usr/bin:/bin", "SOTTO_RELEASE_ENV": str(tmp_path / "none.env")}
    result = subprocess.run(
        ["bash", str(RELEASE_ENV), "print", "A"], env=env, capture_output=True, text=True
    )
    assert result.returncode != 0
    assert "not found" in result.stderr


# --- fetch-wake-models.sh: the gitignored wake-word models --------------------------

WAKE_FILES = {
    "embedding_model.tflite": b"embedding",
    "hey_sotto_speaker.tflite": b"speaker",
    "hey_sotto.tflite": b"classifier",
    "melspectrogram.tflite": b"melspec",
    "voicematch_refs.bin": b"refs",
}


@pytest.fixture
def wake(tmp_path: Path) -> dict[str, Any]:
    """A fake release download directory, a checksum list for it, and a `gh` stub."""
    import hashlib

    download = tmp_path / "download"
    download.mkdir()
    for name, body in WAKE_FILES.items():
        (download / name).write_bytes(body)
    listing = tmp_path / "list.sha256"
    lines = ["# test list", "release-tag wake-models-test"]
    lines += [f"{hashlib.sha256(b).hexdigest()}  {n}" for n, b in WAKE_FILES.items()]
    listing.write_text("\n".join(lines) + "\n")
    bin_dir = tmp_path / "ghbin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    # Copies the fake download into --dir and records the tag it was asked for. No network.
    gh.write_text(
        '#!/bin/bash\necho "$@" >> "$GH_LOG"\n'
        'while [[ $# -gt 0 ]]; do [[ "$1" == "--dir" ]] && dir="$2"; shift; done\n'
        'cp "$FAKE_DOWNLOAD"/* "$dir"/\n'
    )
    gh.chmod(0o755)
    return {
        "dir": download,
        "dest": tmp_path / "assets" / "oww",
        "log": tmp_path / "gh.log",
        "env": {
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "SOTTO_WAKE_MODELS_LIST": str(listing),
            "FAKE_DOWNLOAD": str(download),
            "GH_LOG": str(tmp_path / "gh.log"),
        },
    }


def _fetch_wake(wake: dict[str, Any]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(FETCH_WAKE), str(wake["dest"])],
        env=wake["env"],
        capture_output=True,
        text=True,
    )


def test_fetch_wake_models_installs_all_five_after_verifying(wake: dict[str, Any]) -> None:
    result = _fetch_wake(wake)
    assert result.returncode == 0, result.stderr
    for name, body in WAKE_FILES.items():
        assert (wake["dest"] / name).read_bytes() == body
    assert "release download wake-models-test" in wake["log"].read_text()


def test_fetch_wake_models_names_a_missing_file_and_installs_nothing(wake: dict[str, Any]) -> None:
    (wake["dir"] / "hey_sotto.tflite").unlink()
    result = _fetch_wake(wake)
    assert result.returncode != 0
    assert "hey_sotto.tflite is missing" in result.stderr
    assert not wake["dest"].exists()


def test_fetch_wake_models_names_an_altered_file_and_installs_nothing(wake: dict[str, Any]) -> None:
    (wake["dir"] / "melspectrogram.tflite").write_bytes(b"tampered")
    result = _fetch_wake(wake)
    assert result.returncode != 0
    assert "melspectrogram.tflite has sha256" in result.stderr
    assert not wake["dest"].exists()


def _rewrite_list(wake: dict[str, Any], edit: Any) -> None:
    listing = Path(wake["env"]["SOTTO_WAKE_MODELS_LIST"])
    listing.write_bytes(edit(listing.read_bytes()))


def test_fetch_wake_models_reads_a_list_with_no_final_newline(wake: dict[str, Any]) -> None:
    _rewrite_list(wake, lambda raw: raw.rstrip(b"\n"))
    result = _fetch_wake(wake)
    assert result.returncode == 0, result.stderr
    assert (wake["dest"] / "voicematch_refs.bin").read_bytes() == WAKE_FILES["voicematch_refs.bin"]
    assert "Installed 5 " in result.stdout


def test_fetch_wake_models_needs_all_five_names_in_the_list(wake: dict[str, Any]) -> None:
    def drop_last(raw: bytes) -> bytes:
        return b"\n".join(raw.rstrip(b"\n").split(b"\n")[:-1]) + b"\n"

    _rewrite_list(wake, drop_last)
    result = _fetch_wake(wake)
    assert result.returncode != 0
    assert "voicematch_refs.bin" in result.stderr
    assert not wake["dest"].exists()


def test_fetch_wake_models_rejects_a_hostile_name(wake: dict[str, Any]) -> None:
    _rewrite_list(wake, lambda raw: raw + b"0" * 64 + b"  ../escape\n")
    result = _fetch_wake(wake)
    assert result.returncode != 0
    assert "invalid file name" in result.stderr
    assert not wake["dest"].exists()
    assert not (wake["dest"].parent.parent / "escape").exists()


def test_fetch_wake_models_downloads_only_the_listed_files(wake: dict[str, Any]) -> None:
    assert _fetch_wake(wake).returncode == 0
    log = wake["log"].read_text()
    for name in WAKE_FILES:
        assert f"--pattern {name}" in log


def test_fetch_wake_models_ignores_the_list_override_in_actions(wake: dict[str, Any]) -> None:
    wake["env"]["GITHUB_ACTIONS"] = "true"
    result = _fetch_wake(wake)
    assert result.returncode != 0
    assert "wake-models-v1" in wake["log"].read_text()
    assert "wake-models-test" not in wake["log"].read_text()
    assert not wake["dest"].exists()


def test_the_committed_wake_list_names_the_tag_and_all_five_models() -> None:
    text = WAKE_LIST.read_text()
    assert re.search(r"^release-tag wake-models-v1$", text, re.M)
    for name in WAKE_FILES:
        assert re.search(rf"^[0-9a-f]{{64}}  {re.escape(name)}$", text, re.M), name


def test_release_env_run_never_runs_env_or_bash_found_through_path(tmp_path: Path) -> None:
    """The forwarder holds the keys, so it must not find `env` or `bash` on the caller's PATH."""
    planted = tmp_path / "planted-bin"
    planted.mkdir()
    marker = tmp_path / "planted.log"
    for name in ("env", "bash", "dirname", "cat"):
        (planted / name).write_text(f'#!/bin/bash\necho "{name} $*" >> "{marker}"\nexit 77\n')
        (planted / name).chmod(0o755)
    env_file = tmp_path / "release.env"
    env_file.write_text("SOTTO_ANDROID_KEYSTORE=/secret/release.jks\n")
    caller_path = f"{planted}:/usr/bin:/bin"
    result = subprocess.run(
        [
            str(RELEASE_ENV),
            "run",
            "SOTTO_ANDROID_KEYSTORE",
            "--",
            "/bin/sh",
            "-c",
            'echo "path=$PATH"; echo "key=$SOTTO_ANDROID_KEYSTORE"',
        ],
        env={"PATH": caller_path, "SOTTO_RELEASE_ENV": str(env_file)},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert not marker.exists(), marker.read_text()
    assert f"path={caller_path}" in result.stdout.splitlines()
    assert "key=/secret/release.jks" in result.stdout.splitlines()


def test_release_env_purges_imported_functions(tmp_path: Path) -> None:
    marker = tmp_path / "func.log"
    env_file = tmp_path / "release.env"
    env_file.write_text("SOTTO_ANDROID_KEYSTORE=/secret/release.jks\n")
    env = {"PATH": "/usr/bin:/bin", "SOTTO_RELEASE_ENV": str(env_file)}
    for name in ("set", "export", "exec"):
        env[f"BASH_FUNC_{name}%%"] = f'() {{ echo {name} >> "{marker}"; builtin {name} "$@"; }}'
    result = subprocess.run(
        [str(RELEASE_ENV), "run", "SOTTO_ANDROID_KEYSTORE", "--", "/usr/bin/true"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert not marker.exists(), marker.read_text()


def test_release_env_has_an_absolute_shebang_and_fixes_path() -> None:
    text = RELEASE_ENV.read_text()
    assert text.startswith("#!/bin/bash\n")
    assert 'PATH="/usr/bin:/bin:/usr/sbin:/sbin"' in text
    assert "exec /usr/bin/env " in text


def test_a_symlinked_build_tools_directory_is_refused(stub: dict[str, Any]) -> None:
    real = _make_stub_sdk(stub["tmp"] / "real", ("35.0.0",)) / "build-tools" / "35.0.0"
    sdk = stub["tmp"] / "linked-sdk"
    (sdk / "build-tools").mkdir(parents=True)
    (sdk / "build-tools" / "35.0.0").symlink_to(real)
    result = _stub_sign(stub, ANDROID_HOME=str(sdk))
    assert result.returncode != 0
    assert "35.0.0" in result.stderr
    assert not (stub["tmp"] / "out" / "sotto.apk").exists()


def test_jvm_hooks_in_the_environment_never_reach_keytool_or_apksigner(
    stub: dict[str, Any],
) -> None:
    probe = stub["tmp"] / "jvm-env.log"
    keytool = Path(stub["env"]["JAVA_HOME"]) / "bin" / "keytool"
    keytool.write_text(
        "#!/bin/bash\n"
        "env | /usr/bin/grep -E '^(JAVA_TOOL_OPTIONS|_JAVA_OPTIONS|JDK_JAVA_OPTIONS)='"
        f" >> '{probe}'\n"
        "echo 'openjdk version \"17.0.9\" 2024-10-15' >&2\n"
    )
    result = _stub_sign(
        stub,
        JAVA_TOOL_OPTIONS="-javaagent:/evil.jar",
        _JAVA_OPTIONS="-javaagent:/evil.jar",
        JDK_JAVA_OPTIONS="-javaagent:/evil.jar",
    )
    assert result.returncode == 0, result.stderr
    assert probe.exists(), "the probe keytool never ran"
    assert probe.read_text() == ""
