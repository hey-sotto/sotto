# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The AGPL-3.0 per-file header tool applies and verifies headers (issue #53).

This test lives in the required Python gate so header coverage is enforced on
every CI run, even though the tool itself spans the whole repository tree.
"""

import importlib.util
import tomllib
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
TOOL_PATH = REPO_ROOT / "scripts" / "license_headers.py"
PYPROJECT = REPO_ROOT / "server" / "orchestrator" / "pyproject.toml"
PRECOMMIT_CONFIG = REPO_ROOT / ".pre-commit-config.yaml"


def _load_tool():
    spec = importlib.util.spec_from_file_location("license_headers", TOOL_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def tool():
    if not TOOL_PATH.exists():
        pytest.fail(f"license header tool missing at {TOOL_PATH}")
    return _load_tool()


def test_header_matches_declared_project_license(tool):
    """The SPDX identifier must match the license declared in pyproject."""
    declared = tomllib.loads(PYPROJECT.read_text())["project"]["license"]["text"]
    header = "\n".join(tool.header_lines("#"))
    assert f"SPDX-License-Identifier: {declared}" in header
    assert "AGPL-3.0-or-later" in header


def test_apply_and_detect_roundtrip(tool):
    body = "x = 1\n"
    stamped = tool.apply_header(body, "#")
    assert tool.has_header(stamped)
    assert not tool.has_header(body)
    assert stamped.endswith(body)


def test_apply_is_idempotent(tool):
    body = "fn main() {}\n"
    once = tool.apply_header(body, "//")
    twice = tool.apply_header(once, "//")
    assert once == twice


def test_apply_preserves_shebang(tool):
    body = "#!/usr/bin/env bash\nset -euo pipefail\n"
    stamped = tool.apply_header(body, "#")
    lines = stamped.splitlines()
    assert lines[0] == "#!/usr/bin/env bash"
    assert lines[1].startswith("# SPDX-License-Identifier")
    assert tool.has_header(stamped)


def test_apply_uses_comment_prefix(tool):
    stamped = tool.apply_header("let x = 1\n", "//")
    assert stamped.startswith("// SPDX-License-Identifier")


def test_apply_preserves_a_bare_first_line_directive(tool):
    """A shebang-only file with no trailing newline must not fuse with the header."""
    stamped = tool.apply_header("#!/usr/bin/env bash", "#")
    lines = stamped.splitlines()
    assert lines[0] == "#!/usr/bin/env bash"
    assert lines[1].startswith("# SPDX-License-Identifier")
    assert tool.has_header(stamped)


def test_apply_preserves_swift_tools_version(tool):
    """SwiftPM requires the tools-version directive to remain the first line."""
    body = "// swift-tools-version: 5.9\nimport PackageDescription\n"
    stamped = tool.apply_header(body, "//")
    lines = stamped.splitlines()
    assert lines[0] == "// swift-tools-version: 5.9"
    assert lines[1].startswith("// SPDX-License-Identifier")
    assert tool.has_header(stamped)


def test_every_target_file_is_headered(tool):
    """The definition of done: all appropriate source files carry the header.

    This checks for the literal AGPL SPDX line near the top rather than reusing
    the tool's own ``has_header`` predicate, so the enforcement is independent of
    the detector it verifies.
    """
    wanted = "SPDX-License-Identifier: AGPL-3.0-or-later"
    missing = [
        path.relative_to(REPO_ROOT).as_posix()
        for path in tool.iter_targets(REPO_ROOT)
        if wanted not in "\n".join(path.read_text(encoding="utf-8").splitlines()[:5])
    ]
    assert not missing, "files missing an AGPL-3.0 header:\n" + "\n".join(missing)


def test_precommit_config_enforces_license_headers():
    """A pre-commit hook must run the header check so a bare file is caught locally.

    The header check was enforced only in the required Python gate; without a
    pre-commit hook a contributor found out a header was missing only after CI
    ran. This wires the same ``--check`` invocation into ``.pre-commit-config.yaml``
    so the failure surfaces before the commit lands (issue #245).
    """
    config = yaml.safe_load(PRECOMMIT_CONFIG.read_text(encoding="utf-8"))
    hooks = [
        hook
        for repo in config["repos"]
        for hook in repo.get("hooks", [])
        if "license_headers.py --check" in hook.get("entry", "")
    ]
    assert hooks, "no pre-commit hook runs scripts/license_headers.py --check"

    hook = hooks[0]
    # The tool discovers its own targets via ``git ls-files``, so filenames must
    # not be passed through, and it must fire for every stamped language, not just
    # the file that happened to change.
    assert hook.get("pass_filenames") is False
    scoped = hook.get("files", "")
    for suffix in ("py", "sh", "rs", "kt", "kts", "swift"):
        assert suffix in scoped, f"pre-commit header hook does not scope .{suffix}"
