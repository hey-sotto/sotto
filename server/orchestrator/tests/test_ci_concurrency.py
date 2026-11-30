# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Contract test: no Linux CI job claims a fixed host resource on the shared daemon.

A GitHub-hosted runner is one job per VM, so none of this can collide there. The
rules stay because the same workflows must be safe on a shared daemon (the self-hosted
pool in ``deploy/ci-runners/README.md`` shares one daemon's containers, image tags,
compose projects, and every host port). Any workflow that
publishes a fixed host port, names a container, tags an image, or names a compose
project with a literal fails or cross-contaminates when two runs overlap, which
reads like a flake. This test scans every workflow so a regression fails the
required gate rather than showing up as an intermittent red run.

It reads workflow text only; it binds no port and starts no process.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = sorted(
    p for p in (REPO_ROOT / ".github" / "workflows").iterdir() if p.suffix in {".yml", ".yaml"}
)

# A published port with an explicit host side: "5432:5432", "127.0.0.1:80:80".
FIXED_HOST_PORT = re.compile(r"^(?:[\d.]+:)?\d+:\d+(?:/\w+)?$")
# `docker run ... -p 8000:8000`, `--publish 8000:8000`.
DOCKER_PUBLISH = re.compile(r"(?:^|\s)(?:-p|--publish)[ =](?:[\d.]+:)?\d+:\d+")
DOCKER_NAME = re.compile(r"--name[ =]([^\s\\]+)")
COMPOSE_PROJECT_FLAG = re.compile(r"\bcompose\b[^\n]*\s-p\s+([^\s\\]+)")


def _load(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text())


def _linux_jobs(path: Path) -> list[tuple[str, dict[str, Any]]]:
    jobs = _load(path)["jobs"]
    return [(name, job) for name, job in jobs.items() if "ubuntu" in str(job.get("runs-on", ""))]


def _scripts(job: dict[str, Any]) -> str:
    return "\n".join(step.get("run", "") for step in job.get("steps", []))


def test_workflows_are_present() -> None:
    assert WORKFLOWS, "expected workflows under .github/workflows"


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_no_service_container_publishes_a_fixed_host_port(path: Path) -> None:
    for name, job in _linux_jobs(path):
        for service, spec in (job.get("services") or {}).items():
            for port in spec.get("ports", []):
                assert not FIXED_HOST_PORT.match(str(port)), (
                    f"{path.name}:{name}:{service} publishes fixed host port {port!r}; "
                    "publish the container port only and read it from job.services"
                )


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_no_step_publishes_a_fixed_host_port(path: Path) -> None:
    for name, job in _linux_jobs(path):
        match = DOCKER_PUBLISH.search(_scripts(job))
        assert match is None, (
            f"{path.name}:{name} runs docker with a fixed host port ({match and match.group(0)!r})"
        )


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_named_containers_and_compose_projects_are_per_run(path: Path) -> None:
    for name, job in _linux_jobs(path):
        script = _scripts(job)
        for container in DOCKER_NAME.findall(script):
            assert "$" in container, (
                f"{path.name}:{name} names a container {container!r} with a literal; "
                "suffix it with the run id so two runs cannot collide"
            )
        for project in COMPOSE_PROJECT_FLAG.findall(script):
            assert "$" in project, f"{path.name}:{name} uses a literal compose project {project!r}"
        env_project = (job.get("env") or {}).get("COMPOSE_PROJECT_NAME")
        if env_project is not None:
            assert "github.run_id" in str(env_project), (
                f"{path.name}:{name} COMPOSE_PROJECT_NAME must include github.run_id"
            )


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_compose_is_never_run_under_the_default_project_in_a_linux_job(path: Path) -> None:
    # Without COMPOSE_PROJECT_NAME or -p, compose names the project after the
    # checkout directory, which is identical across runs on every runner.
    for name, job in _linux_jobs(path):
        invokes_compose = re.search(r"docker compose|\$COMPOSE\b", _scripts(job))
        if not invokes_compose:
            continue
        env = job.get("env") or {}
        pinned = "COMPOSE_PROJECT_NAME" in env or re.search(
            r"\bcompose\b[^\n]*\s-p\s", str(env.get("COMPOSE", ""))
        )
        assert pinned, f"{path.name}:{name} runs compose with the default project name"


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_image_tags_are_not_a_fixed_ci_tag(path: Path) -> None:
    text = path.read_text()
    assert not re.search(r"sotto-[a-z]+:ci(?![-\w])", text), (
        f"{path.name} tags or runs a fixed sotto-*:ci image; suffix it with the run id"
    )
