# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
# ruff: noqa: F821
"""PyInstaller spec: the self-contained orchestrator the Mac app bundles (#469).

A onedir build: an executable named ``sotto-orchestrator`` beside an ``_internal``
folder of libraries and data. Onedir (not onefile) so nothing is unpacked to a temp
directory on each launch and every Mach-O inside can be code-signed inside out.

Build it with ``mac-app/scripts/build-orchestrator.sh``; this spec is not run by hand.
"""

from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
)

component_root = Path(SPECPATH).parent

# uvicorn.run("orchestrator.main:app") imports by string, and the migration scripts are
# loaded from files at runtime, so neither is visible to PyInstaller's import analysis.
hiddenimports = (
    collect_submodules("orchestrator")
    + collect_submodules("uvicorn")
    + collect_submodules("alembic")
    + collect_submodules("sqlalchemy.dialects.sqlite")
    + ["orchestrator.main"]
)

datas = (
    # alembic.ini and the migration scripts, at the bundle root (see db.alembic_ini_path).
    [(str(component_root / "migrations"), "migrations")]
    # Fixtures, task sets and prompt notes the package reads with importlib.resources.
    + collect_data_files("orchestrator")
    + collect_data_files("alembic")
    + collect_data_files("tzdata")
    + collect_data_files("jsonschema_specifications")
)

# sqlite-vec ships the vec0 loadable extension as a dylib next to its Python module.
binaries = collect_dynamic_libs("sqlite_vec")

a = Analysis(
    [str(component_root / "packaging" / "entry.py")],
    pathex=[str(component_root / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "pytest", "ruff", "setuptools", "pkg_resources"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="sotto-orchestrator",
    debug=False,
    strip=False,
    upx=False,
    console=True,
    # Signing is done by mac-app/scripts/package.sh, inside out, with the hardened
    # runtime; PyInstaller's own signing would be a second, unordered pass.
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="sotto-orchestrator",
)
