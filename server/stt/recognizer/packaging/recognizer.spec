# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors
# ruff: noqa: F821
"""PyInstaller spec: the self-contained recognizer the Mac app bundles (stt-mac-app).

A onedir build: an executable named ``sotto-recognizer`` beside an ``_internal`` folder,
so every Mach-O inside can be code-signed inside out. No model goes in the bundle: the
Mac app downloads it after the owner opts in.

The decoder is libopus alone (loaded through ctypes), so PyAV and FFmpeg, and with them
the GPL libx264 and libx265 that PyAV's wheel carries, are excluded.
``mac-app/scripts/check-recognizer-bundle.sh`` fails a build that carries any of them.
Build it with ``mac-app/scripts/build-recognizer.sh``; this spec is not run by hand.
"""

import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules

component_root = Path(SPECPATH).parent

# uvicorn imports its protocol and loop implementations by string.
hiddenimports = collect_submodules("uvicorn") + collect_submodules("recognizer")

# sherpa-onnx and onnxruntime ship their native libraries beside the Python modules.
binaries = collect_dynamic_libs("sherpa_onnx") + collect_dynamic_libs("onnxruntime")

# The libopus dylib the packaging script builds from the pinned upstream source, found by the
# decoder next to the frozen executable. It is set only when the build supplies it.


libopus = os.environ.get("SOTTO_RECOGNIZER_LIBOPUS")
if libopus:
    binaries.append((libopus, "."))

a = Analysis(
    [str(component_root / "packaging" / "entry.py")],
    pathex=[str(component_root / "src")],
    binaries=binaries,
    datas=[],
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "pytest", "ruff", "setuptools", "pkg_resources", "av"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="sotto-recognizer",
    debug=False,
    strip=False,
    upx=False,
    console=True,
    # Signing is done by mac-app/scripts/package.sh, inside out, with the hardened runtime.
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="sotto-recognizer",
)
