# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Guards for the self-contained (PyInstaller onedir) orchestrator build (#469)."""

from __future__ import annotations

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


def test_lockfile_records_the_packaging_extra() -> None:
    lock = (COMPONENT_ROOT / "uv.lock").read_text(encoding="utf-8")
    assert "pyinstaller" in lock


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
