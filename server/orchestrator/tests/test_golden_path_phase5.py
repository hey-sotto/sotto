# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Contract test: the Phase 5 golden-path full-stack compose bring-up.

Issue #89 pins the automated golden path that proves SOTTO's packaging actually
works: CI brings up the compose stack from a clean checkout, every service reports
healthy, one text completion turn succeeds end to end against a fake model, and the
teardown leaves nothing behind. The bring-up runs in GitHub Actions (it needs a
Docker daemon), so the executable slice is the workflow itself; this test is the
required-gate guard that keeps the workflow, the CI compose override, the
deterministic stand-in, and the docs from drifting apart.

Per docs/specs/testing.md sections 1 and 8, the CI slice replaces every backend
that needs a real model or a GPU (the model engine and the two speech services)
with a deterministic stand-in. The real service images are built and validated by
docker-images.yml; the real full install on each deploy path is test:hardware.

It lives with the orchestrator suite because that is the required CI gate, in the
same spirit as test_ci_workflow.py and test_compose_alignment.py, though it governs
repository-level build and deploy tooling.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "golden-path-phase5.yml"
CI_OVERRIDE = REPO_ROOT / "server" / "docker-compose.ci.yml"
BASE_COMPOSE = REPO_ROOT / "server" / "docker-compose.yml"
STANDIN_DIR = REPO_ROOT / "deploy" / "ci"
STANDIN_SCRIPT = STANDIN_DIR / "stand_in.py"
STANDIN_DOCKERFILE = STANDIN_DIR / "Dockerfile"
TESTING_SPEC = REPO_ROOT / "docs" / "specs" / "testing.md"


# --- The workflow: fires like the other gates and runs on a Docker host. -------


@pytest.fixture(scope="module")
def workflow() -> dict[str, Any]:
    assert WORKFLOW.is_file(), "the Phase 5 golden-path workflow must exist"
    return yaml.safe_load(WORKFLOW.read_text())


def _job(workflow: dict[str, Any]) -> dict[str, Any]:
    jobs = workflow["jobs"]
    assert len(jobs) == 1, "the golden path is a single bring-up job"
    return next(iter(jobs.values()))


def _run_script(job: dict[str, Any]) -> str:
    """Concatenate every run: script across a job's steps for substring checks."""
    return "\n".join(step.get("run", "") for step in job.get("steps", []))


def test_workflow_triggers_on_prs_and_integration_branches(workflow: dict[str, Any]) -> None:
    # PyYAML parses the bare on: key as the boolean True, so read it either way.
    triggers = workflow.get("on", workflow.get(True))
    assert set(triggers) == {"push", "pull_request"}
    for event in ("push", "pull_request"):
        branches = triggers[event]["branches"]
        assert "main" in branches
        assert any("milestone" in b for b in branches)


def test_job_runs_on_a_linux_docker_host(workflow: dict[str, Any]) -> None:
    job = _job(workflow)
    runs_on = job.get("runs-on", "")
    runs_on = " ".join(runs_on) if isinstance(runs_on, list) else str(runs_on)
    # The compose stack runs on the CI_RUNNER_LINUX runner (default GitHub-hosted ubuntu,
    # flip-able to a self-hosted Linux runner), where Docker and its daemon are available (#225).
    assert "ubuntu" in runs_on, "the compose stack needs a Linux Docker host"


def test_job_brings_up_the_full_stack_from_both_compose_files(workflow: dict[str, Any]) -> None:
    # The compose command is shared through a job-level env var, so the two files
    # are pinned there rather than in a run: line.
    job = _job(workflow)
    compose = job.get("env", {}).get("COMPOSE", "")
    # The base stack plus the CI override that swaps in the deterministic stand-ins.
    assert "server/docker-compose.yml" in compose
    assert "server/docker-compose.ci.yml" in compose
    # A clean checkout builds the images and blocks until every service is healthy.
    script = _run_script(job)
    assert "up -d" in script
    assert "--build" in script
    assert "--wait" in script


def test_job_compose_project_is_unique_per_run(workflow: dict[str, Any]) -> None:
    # Two Linux runners share one Docker daemon, so a fixed project name would make
    # the second run adopt (and then tear down) the first run's containers and
    # volumes. The name carries the run id and attempt, and the teardown's volume
    # check is scoped to it.
    job = _job(workflow)
    env = job["env"]
    project = env["COMPOSE_PROJECT_NAME"]
    assert "github.run_id" in project and "github.run_attempt" in project
    assert " -p " not in env["COMPOSE"], "the project name comes from COMPOSE_PROJECT_NAME"
    script = _run_script(job)
    assert "name=sotto-golden-path " not in script
    assert "COMPOSE_PROJECT_NAME" in script, "the leftover-volume check is per run"


def test_job_asserts_every_service_health(workflow: dict[str, Any]) -> None:
    job = _job(workflow)
    script = _run_script(job)
    # Orchestrator liveness and readiness (readiness calls the model backend).
    assert "/health/ready" in script
    assert "127.0.0.1:8000" in script
    # The two speech services answer their health endpoints on their dialed ports,
    # reached by service name because the CI stack publishes nothing to the host.
    assert "http://tts:8880/health" in script
    assert "http://stt:8001/health" in script
    # The Postgres store reports ready.
    assert "pg_isready" in script


def test_job_probes_from_inside_the_compose_network(workflow: dict[str, Any]) -> None:
    # A published host port is a host-wide lock on the shared self-hosted runner
    # (it drives the host Docker daemon and shares its network namespace), so a
    # concurrent job or a container left by a cancelled run fails the bring-up
    # with "port is already allocated". The gate must claim no host resource:
    # every probe runs inside the stack, never against 127.0.0.1 on the runner.
    job = _job(workflow)
    script = _run_script(job)
    assert "exec -T orchestrator" in script, "probes run inside the compose network"
    assert "curl" not in script, "a runner-side curl implies a published host port"


def test_job_runs_one_end_to_end_text_turn(workflow: dict[str, Any]) -> None:
    job = _job(workflow)
    script = _run_script(job)
    assert "/v1/chat/completions" in script
    # The chat surface takes model "sotto", never a raw backend tag (api.md 6).
    assert '"model": "sotto"' in script
    # The reply is asserted, not just fetched: the turn must actually complete.
    assert "chat.completion" in script


def test_job_tears_down_cleanly_and_asserts_no_leftovers(workflow: dict[str, Any]) -> None:
    job = _job(workflow)
    steps = job["steps"]
    teardown = [s for s in steps if "down" in s.get("run", "") and "-v" in s.get("run", "")]
    assert teardown, "a teardown step must run docker compose down -v"
    step = teardown[-1]
    # Teardown always runs, even when an assertion above failed, so a red run does
    # not orphan containers or volumes on the runner.
    assert step.get("if") == "always()"
    assert "--remove-orphans" in step["run"]
    # Clean teardown is asserted, not assumed: no service container survives.
    assert "ps" in step["run"]


# --- The CI compose override: deterministic stand-ins, real orchestrator. ------


class _ComposeLoader(yaml.SafeLoader):
    """SafeLoader that understands Compose's list-merge tags.

    Compose merges list fields across files by appending, so an override cannot
    unpublish a base file's ports with a plain empty list; it needs the `!reset`
    tag. PyYAML has no constructor for that tag and refuses the document, so the
    tags are resolved here to the value they carry.
    """


def _construct_merge_tag(loader: yaml.SafeLoader, node: yaml.Node) -> Any:
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    return loader.construct_scalar(node)


for _tag in ("!reset", "!override"):
    _ComposeLoader.add_constructor(_tag, _construct_merge_tag)


@pytest.fixture(scope="module")
def override() -> dict[str, Any]:
    assert CI_OVERRIDE.is_file(), "the CI compose override must exist"
    return yaml.load(CI_OVERRIDE.read_text(), Loader=_ComposeLoader)


def _healthcheck_text(service: dict[str, Any]) -> str:
    hc = service.get("healthcheck", {})
    test = hc.get("test", "")
    return " ".join(test) if isinstance(test, list) else str(test)


def test_override_adds_a_fake_model_backend(override: dict[str, Any]) -> None:
    services = override["services"]
    assert "fake-model" in services, "a stand-in model backend must be added"
    fake = services["fake-model"]
    # Built from the shared stand-in context, not a production image.
    build = fake["build"]
    context = build if isinstance(build, str) else build.get("context")
    assert "deploy/ci" in context
    # It plays the model role and is health-gated so up --wait blocks on it.
    assert fake["environment"]["STANDIN_ROLE"] == "model"
    assert _healthcheck_text(fake), "the fake model needs a healthcheck for up --wait"


def test_override_points_the_orchestrator_at_the_fake_model(override: dict[str, Any]) -> None:
    env = override["services"]["orchestrator"]["environment"]
    # The one production knob the golden path repoints: OLLAMA_HOST at the stand-in.
    assert env["OLLAMA_HOST"] == "http://fake-model:11434"
    # The stand-in ignores the tag, but the orchestrator reports it, so pin one.
    assert env["SOTTO_MODEL"]


def test_override_stands_in_the_speech_services(override: dict[str, Any]) -> None:
    services = override["services"]
    for name in ("tts", "stt"):
        service = services[name]
        build = service["build"]
        context = build if isinstance(build, str) else build.get("context")
        assert "deploy/ci" in context, f"{name} must use the deterministic stand-in"
        assert service["environment"]["STANDIN_ROLE"] == name
        assert _healthcheck_text(service), f"{name} needs a healthcheck for up --wait"


def test_override_publishes_no_host_ports(override: dict[str, Any]) -> None:
    # The counterpart to test_job_probes_from_inside_the_compose_network: the base
    # stack publishes 8000, 8880, and 8001, and the override must clear every one
    # of them so two golden-path runs can never collide on the runner's ports.
    base = yaml.load(BASE_COMPOSE.read_text(), Loader=_ComposeLoader)
    published = [name for name, svc in base["services"].items() if svc.get("ports")]
    assert published, "the base stack is expected to publish ports"
    for name in published:
        service = override["services"].get(name, {})
        assert service.get("ports") == [], (
            f"{name} must clear its base ports in CI (ports: !reset [])"
        )


def test_override_does_not_leak_a_committed_secret(override: dict[str, Any]) -> None:
    # The base stack requires POSTGRES_PASSWORD as an interpolated secret; the
    # override must not bake a literal in (the workflow supplies it from env).
    text = CI_OVERRIDE.read_text()
    assert "POSTGRES_PASSWORD: sotto" not in text
    assert "SOTTO_IROH_SECRET" not in text


# --- The stand-in: one tiny image, three deterministic roles. ------------------


def test_standin_dockerfile_is_a_thin_python_image() -> None:
    assert STANDIN_DOCKERFILE.is_file(), "the stand-in needs a Dockerfile"
    text = STANDIN_DOCKERFILE.read_text()
    assert "python:3.13" in text, "the stand-in rides the stdlib, no extra deps"
    assert "stand_in.py" in text


def test_standin_serves_the_model_backend_contract() -> None:
    assert STANDIN_SCRIPT.is_file(), "the stand-in script must exist"
    text = STANDIN_SCRIPT.read_text()
    # The role selector and all three roles the golden path needs. Only the model
    # role is special-cased in code; tts and stt fall through to /health, so the
    # role names are asserted as bare substrings (the docstring names all three).
    assert "STANDIN_ROLE" in text
    assert 'ROLE == "model"' in text
    for role in ("model", "tts", "stt"):
        assert role in text
    # Every role answers /health so the compose healthcheck can gate it.
    assert "/health" in text
    # The model role speaks the Ollama-compatible surface the orchestrator dials:
    # /v1/models for readiness and a streamed OpenAI SSE completion (agent-loop 9,
    # api.md 6), terminated by the [DONE] sentinel the OllamaModelClient expects.
    assert "/v1/models" in text
    assert "/v1/chat/completions" in text
    assert "chat.completion.chunk" in text
    assert "[DONE]" in text


# --- The docs: testing.md pins the Phase 5 golden path, aligned with quickstart.


@pytest.fixture(scope="module")
def testing_spec() -> str:
    return TESTING_SPEC.read_text()


def test_testing_spec_documents_the_phase5_golden_path(testing_spec: str) -> None:
    lowered = testing_spec.lower()
    assert "phase 5" in lowered
    # The four acceptance points from the issue must be described.
    assert "golden-path-phase5.yml" in testing_spec
    assert "docker-compose.ci.yml" in testing_spec
    assert "stand-in" in lowered
    assert "/v1/chat/completions" in testing_spec
    # Aligned with the quickstart's verify step (docs/quickstart.md section 5).
    assert "quickstart" in lowered


def test_testing_spec_has_no_em_dashes(testing_spec: str) -> None:
    assert "—" not in testing_spec
