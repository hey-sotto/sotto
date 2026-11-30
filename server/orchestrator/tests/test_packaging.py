# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Guards for the self-contained (PyInstaller onedir) orchestrator build (#469)."""

from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from orchestrator import db

COMPONENT_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = COMPONENT_ROOT.parents[1]
SPEC = COMPONENT_ROOT / "packaging" / "orchestrator.spec"
BUILD_SCRIPT = REPO_ROOT / "mac-app" / "scripts" / "build-orchestrator.sh"


def _pyproject() -> dict:
    return tomllib.loads((COMPONENT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def test_packaging_extra_is_pyinstaller_only() -> None:
    extras = _pyproject()["project"]["optional-dependencies"]
    assert "packaging" in extras
    names = [req.split(">")[0].split("=")[0].split("[")[0].strip() for req in extras["packaging"]]
    assert names == ["pyinstaller"], "the build extra must add nothing but the freezer"


def test_dev_extra_does_not_pull_the_packaging_extra() -> None:
    extras = _pyproject()["project"]["optional-dependencies"]
    assert not any("pyinstaller" in req or "packaging" in req for req in extras["dev"])


def test_pyinstaller_is_not_a_runtime_dependency() -> None:
    deps = _pyproject()["project"]["dependencies"]
    assert not any("pyinstaller" in dep.lower() for dep in deps)


def test_lockfile_is_current_for_the_packaging_extra() -> None:
    """A pyproject bump without a relock fails here, not on release day."""
    result = subprocess.run(
        ["uv", "lock", "--check", "--offline"],
        cwd=COMPONENT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    lock = (COMPONENT_ROOT / "uv.lock").read_text(encoding="utf-8")
    assert 'name = "pyinstaller"' in lock


def test_build_script_uses_the_packaging_extra_not_dev() -> None:
    script = BUILD_SCRIPT.read_text(encoding="utf-8")
    assert "--extra packaging" in script
    assert "--extra dev" not in script
    assert "orchestrator.spec" in script


def test_build_script_uses_its_own_environment_so_dev_packages_cannot_leak_in() -> None:
    script = BUILD_SCRIPT.read_text(encoding="utf-8")
    assert "UV_PROJECT_ENVIRONMENT=" in script


def test_spec_is_a_onedir_build_with_migrations_and_entry_module() -> None:
    spec = SPEC.read_text(encoding="utf-8")
    assert "COLLECT(" in spec, "onedir needs a COLLECT step"
    assert "exclude_binaries=True" in spec
    assert "migrations" in spec
    assert "orchestrator.main" in spec
    assert "sotto-orchestrator" in spec


def test_alembic_ini_is_beside_the_source_checkout() -> None:
    assert db.ALEMBIC_INI == COMPONENT_ROOT / "migrations" / "alembic.ini"
    assert db.ALEMBIC_INI.is_file()


def test_alembic_ini_resolves_inside_the_frozen_bundle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert db.alembic_ini_path() == tmp_path / "migrations" / "alembic.ini"


def _ci_python_version() -> str:
    ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    versions = set(re.findall(r"uv python install (\S+)", ci))
    assert len(versions) == 1, f"CI must test exactly one Python: {versions}"
    return versions.pop()


def test_ci_tests_the_python_the_ops_release_workflow_installs() -> None:
    # The release workflow is in the private sotto-ops repo and runs `uv python install 3.13`
    # (its tests pin that). This canary fails when CI moves to another version, so the ops
    # workflow and its test are updated in the same change.
    assert _ci_python_version() == "3.13"


def _run_build_script(tmp_path: Path) -> list[str]:
    """Run build-orchestrator.sh against a stub uv; return the stub's argument lines."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "uv.log"
    stub = bin_dir / "uv"
    stub.write_text(
        "#!/bin/bash\n"
        'echo "$*" >> "$UV_LOG"\n'
        "while [[ $# -gt 0 ]]; do\n"
        '  if [[ "$1" == "--distpath" ]]; then dist="$2"; fi\n'
        "  shift\n"
        "done\n"
        'mkdir -p "$dist/sotto-orchestrator/_internal"\n'
        'printf "#!/bin/sh\\n" > "$dist/sotto-orchestrator/sotto-orchestrator"\n'
        'chmod +x "$dist/sotto-orchestrator/sotto-orchestrator"\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "UV_LOG": str(log), "HOME": str(tmp_path)}
    result = subprocess.run(
        ["/bin/bash", str(BUILD_SCRIPT), str(tmp_path / "out")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return log.read_text(encoding="utf-8").splitlines()


def test_build_pins_the_python_version_ci_tests(tmp_path: Path) -> None:
    lines = _run_build_script(tmp_path)
    assert len(lines) == 1, lines
    assert f"--python {_ci_python_version()} " in lines[0] + " ", lines[0]


def test_build_uses_the_lockfile_as_is(tmp_path: Path) -> None:
    lines = _run_build_script(tmp_path)
    assert "--locked" in lines[0].split(), lines[0]


def test_spec_leaves_the_freezers_own_dependencies_out_of_the_app() -> None:
    spec = SPEC.read_text(encoding="utf-8")
    assert '"setuptools"' in spec
    assert '"pkg_resources"' in spec
