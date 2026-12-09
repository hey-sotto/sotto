# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Contract test: the required CI workflow gates every component with runnable code.

`.github/workflows/ci.yml` is the required check. The orchestrator (Python) gate
has always lived there; issue #55 extends it to the two client components that now
carry real build files, the Android `app/` and the macOS `mac-app/`. Each must be
linted, statically analysed, unit-tested, and built by CI. The lint and test steps
mirror the per-component gate commands in `CONTRIBUTING.md` and CLAUDE.md; CI adds a
build step on top (an APK assemble, a `swift build`) so a broken build fails here
rather than at release.

This test parses the real workflow so a drift (a job dropped, a gate step removed,
the wrong runner) fails the required gate rather than surfacing as an unbuilt
client at release time. It lives with the orchestrator suite because that is the
required gate, but it governs the repository-level workflow.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"


@pytest.fixture(scope="module")
def workflow() -> dict[str, Any]:
    return yaml.safe_load(CI_WORKFLOW.read_text())


def _jobs(workflow: dict[str, Any]) -> dict[str, Any]:
    return workflow["jobs"]


def _run_script(job: dict[str, Any]) -> str:
    """Concatenate every `run:` script across a job's steps for substring checks."""
    return "\n".join(step.get("run", "") for step in job.get("steps", []))


def _uses(job: dict[str, Any]) -> list[str]:
    return [step.get("uses", "") for step in job.get("steps", [])]


def _runs_on(job: dict[str, Any]) -> str:
    raw = job.get("runs-on", "")
    return " ".join(raw) if isinstance(raw, list) else str(raw)


# --- The workflow still fires on the same refs for every job. ------------------


def test_workflow_triggers_on_prs_and_integration_branches(workflow: dict[str, Any]) -> None:
    # PyYAML parses the bare `on:` key as the boolean True, so read it either way.
    triggers = workflow.get("on", workflow.get(True))
    assert set(triggers) == {"push", "pull_request"}
    # Push builds main only; a milestone-branch push is already covered by its open
    # PR, so the matrix is not run twice (CI-cost control).
    assert "main" in triggers["push"]["branches"]
    # Pull requests still fire on main and on the milestone integration branches.
    pr_branches = triggers["pull_request"]["branches"]
    assert "main" in pr_branches
    assert any("milestone" in b for b in pr_branches)


# --- The Python orchestrator gate stays the required job. ----------------------


def test_orchestrator_job_still_gates_python(workflow: dict[str, Any]) -> None:
    orchestrator = _jobs(workflow)["orchestrator"]
    # Linux jobs run on a GitHub-hosted ubuntu runner.
    assert "ubuntu" in _runs_on(orchestrator)
    script = _run_script(orchestrator)
    assert "ruff format --check" in script
    assert "ruff check" in script
    assert "pytest" in script


# --- Android app: lint, static analysis, unit tests, and a build. -------------


def test_app_job_runs_the_android_gate(workflow: dict[str, Any]) -> None:
    app = _jobs(workflow)["app"]
    # The Android SDK build-tools do not install on ARM64 Linux, so the app gate
    # runs on x86_64 ubuntu-latest. It builds and unit-tests only (no emulator).
    assert "ubuntu" in _runs_on(app).lower()
    script = _run_script(app)
    # The component gate documented in app/README.md and CONTRIBUTING.md.
    assert "ktlintCheck" in script
    assert "detekt" in script
    assert "test" in script
    # The issue asks for a build, not just the gate.
    assert "assembleDebug" in script


def test_app_job_provisions_jdk_17(workflow: dict[str, Any]) -> None:
    app = _jobs(workflow)["app"]
    assert any("setup-java" in u for u in _uses(app)), "app build needs a provisioned JDK"
    java_step = next(s for s in app["steps"] if "setup-java" in s.get("uses", ""))
    # app/README.md pins JDK 17 (source/target/jvmTarget).
    assert str(java_step["with"]["java-version"]) == "17"


def test_app_job_validates_the_gradle_wrapper(workflow: dict[str, Any]) -> None:
    # app/README.md: "Wrapper committed; validated in CI."
    app = _jobs(workflow)["app"]
    assert any("wrapper-validation" in u for u in _uses(app))


# --- macOS supervisor: format lint, lint, unit tests, and a build. ------------


def test_mac_app_job_runs_the_swift_gate(workflow: dict[str, Any]) -> None:
    mac_app = _jobs(workflow)["mac-app"]
    # SwiftPM and the toolchain need a macOS runner.
    assert "macos" in _runs_on(mac_app).lower()
    script = _run_script(mac_app)
    # The component gate documented in mac-app/README.md and CONTRIBUTING.md.
    assert "swiftformat --lint" in script
    assert "swiftlint" in script
    assert "swift test" in script
    # The issue asks for a build, not just the gate.
    assert "swift build" in script


def test_mac_app_job_runs_on_the_hosted_intel_image(workflow: dict[str, Any]) -> None:
    # Hosted macOS arm64 runners (macos-latest) went short on capacity and left the
    # Swift gate unacquired, so it runs on the hosted Intel image. Its end of support is
    # in the job comment.
    assert _runs_on(_jobs(workflow)["mac-app"]) == "macos-15-intel"


# --- Relay: wait on the container's own health, not a host-port probe. ---------


def test_relay_job_waits_for_container_health(workflow: dict[str, Any]) -> None:
    """The relay gate waits for the container to report healthy, not a host probe.

    Probing ``curl localhost:3340/healthz`` from the runner was fragile under the
    self-hosted runner's host-networking plus Docker-out-of-Docker topology
    (issue #274). The relay now self-reports health via a compose healthcheck
    (loopback probe inside the container), and CI blocks on that health status
    with ``docker compose up --wait``, which is immune to the runner's IPv6/DNAT
    quirks. The old host-port ``curl`` probe must be gone.
    """
    relay = _jobs(workflow)["relay"]
    assert "ubuntu" in _runs_on(relay)
    script = _run_script(relay)
    # The compose command is shared through a job-level env var (it carries the
    # per-run project name and the CI override), so the steps invoke $COMPOSE.
    assert "docker compose" in relay["env"]["COMPOSE"]
    assert "$COMPOSE up" in script
    assert "--wait" in script, "CI must block on the container health, not poll a host port"
    assert "relay" in script
    # The flaky host-port probe must not come back.
    assert "curl" not in script


def test_relay_job_is_safe_to_run_twice_on_one_docker_daemon(workflow: dict[str, Any]) -> None:
    """The relay gate claims no host port and no fixed compose project name.

    Two Linux runners share one Docker daemon (and its host network), so a fixed
    project name would make the second run adopt the first run's containers and a
    published 3340 would fail it with "port is already allocated". The project name
    carries the run id and attempt, and a CI override clears the relay's ports.
    """
    relay = _jobs(workflow)["relay"]
    env = relay["env"]
    project = env["COMPOSE_PROJECT_NAME"]
    assert "github.run_id" in project and "github.run_attempt" in project
    assert "deploy/compose.linux-nvidia.yml" in env["COMPOSE"]
    assert "deploy/compose.relay-ci.yml" in env["COMPOSE"], "the override must clear 3340"
    assert " -p " not in env["COMPOSE"], "the project name comes from COMPOSE_PROJECT_NAME"
    teardown = [s for s in relay["steps"] if "down" in s.get("run", "")]
    assert teardown and teardown[-1].get("if") == "always()"
    assert "-v" in teardown[-1]["run"], "the run's relay-data volume must be removed"


def test_orchestrator_job_postgres_uses_an_ephemeral_host_port(workflow: dict[str, Any]) -> None:
    """Postgres is published on a runner-chosen host port, read back from the job.

    A fixed ``5432:5432`` is a host-wide lock on the shared Docker daemon: a second
    Linux runner running the same job would fail to start its service container.
    Publishing only the container port lets the runner pick a free host port, and
    the test URL reads the mapping back from ``job.services``.
    """
    job = _jobs(workflow)["orchestrator"]
    ports = job["services"]["postgres"]["ports"]
    assert [str(p) for p in ports] == ["5432"], "publish the container port only"
    env_urls = [step.get("env", {}).get("SOTTO_TEST_PG_URL", "") for step in job.get("steps", [])]
    url = next(u for u in env_urls if u)
    assert "${{ job.services.postgres.ports['5432'] }}" in url
    assert "localhost:5432" not in url


def test_ci_gate_requires_the_relay_job(workflow: dict[str, Any]) -> None:
    """The aggregate ``CI gate`` again depends on the relay job (issue #274).

    The relay was temporarily dropped from ``gate.needs`` in #272 while its
    ``/healthz`` probe was broken. With the probe fixed, the gate must require it
    once more so a relay regression blocks the merge instead of silently rotting.
    """
    gate = _jobs(workflow)["gate"]
    assert "relay" in gate["needs"], "the CI gate must require the relay job"
