# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Contract test: the three service build contexts ship real Dockerfiles.

Issue #79 adds the Dockerfiles the two compose files already reference but that
did not exist: the orchestrator, the Kokoro TTS service, and the whisper.cpp STT
service. This pins the shape those images must keep so a compose ``build`` or the
CI image job cannot silently regress: every ``build:`` context resolves to a real
Dockerfile, the orchestrator image migrates before it serves and binds the
container interface, no image embeds a secret, and a CI workflow builds all three
and smoke-tests the orchestrator's ``/health``.

It lives with the orchestrator suite because that is the required CI gate, in the
same spirit as ``test_docs_build.py``: it governs repository-level build tooling
rather than the orchestrator runtime itself.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
SERVER = REPO_ROOT / "server"
DEPLOY = REPO_ROOT / "deploy"

ORCH_DOCKERFILE = SERVER / "orchestrator" / "Dockerfile"
TTS_DOCKERFILE = SERVER / "tts" / "Dockerfile"
STT_DOCKERFILE = SERVER / "stt" / "Dockerfile"
SIDECAR_DOCKERFILE = REPO_ROOT / "sidecar" / "Dockerfile"
ORCH_ENTRYPOINT = SERVER / "orchestrator" / "docker-entrypoint.sh"
STT_ENTRYPOINT = SERVER / "stt" / "docker-entrypoint.sh"
ORCH_DOCKERIGNORE = SERVER / "orchestrator" / ".dockerignore"

COMPOSE_FILES = [
    SERVER / "docker-compose.yml",
    DEPLOY / "compose.linux-nvidia.yml",
]
IMAGES_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "docker-images.yml"

# The four service build contexts. The sidecar is containerized only in the
# Linux stack (on the Mac it runs natively), so it is not one of the three
# speech/orchestrator contexts but the Linux compose still builds it, and its
# compose block attributes the Dockerfile to this issue.
ALL_DOCKERFILES = [ORCH_DOCKERFILE, TTS_DOCKERFILE, STT_DOCKERFILE, SIDECAR_DOCKERFILE]
ALL_ENTRYPOINTS = [ORCH_ENTRYPOINT, STT_ENTRYPOINT]


def _build_context(service: dict) -> str | None:
    """Return a service's build context path, whether string or long form."""
    build = service.get("build")
    if isinstance(build, str):
        return build
    if isinstance(build, dict):
        return build.get("context")
    return None


# --- the Dockerfiles exist -------------------------------------------------


@pytest.mark.parametrize(
    "dockerfile",
    ALL_DOCKERFILES,
    ids=lambda p: p.parent.name,
)
def test_dockerfile_exists_and_is_nonempty(dockerfile: Path) -> None:
    assert dockerfile.is_file(), f"missing Dockerfile: {dockerfile}"
    assert dockerfile.read_text().strip(), f"empty Dockerfile: {dockerfile}"


# --- every compose build context has a Dockerfile --------------------------


@pytest.mark.parametrize("compose", COMPOSE_FILES, ids=lambda p: p.name)
def test_every_build_context_has_a_dockerfile(compose: Path) -> None:
    spec = yaml.safe_load(compose.read_text())
    contexts = {
        name: _build_context(svc)
        for name, svc in spec["services"].items()
        if _build_context(svc) is not None
    }
    # The orchestrator plus the two speech services are all built from context.
    assert {"orchestrator", "tts", "stt"} <= set(contexts), contexts
    for name, context in contexts.items():
        resolved = (compose.parent / context / "Dockerfile").resolve()
        assert resolved.is_file(), f"{compose.name}:{name} -> {resolved} does not exist"


# --- orchestrator image contract -------------------------------------------


def test_orchestrator_builds_with_uv() -> None:
    text = ORCH_DOCKERFILE.read_text()
    assert "uv sync" in text, "orchestrator image must install deps with uv"
    # The Postgres driver must be present so the container variant reaches the db.
    assert "postgres" in text, "orchestrator image must include the postgres extra"


def test_orchestrator_migrates_on_start() -> None:
    # Alembic runs before the API serves traffic (config-and-secrets.md 8). The
    # entrypoint owns that, so the image must invoke it.
    text = ORCH_DOCKERFILE.read_text()
    assert "docker-entrypoint.sh" in text, "orchestrator image must use the entrypoint"
    assert ORCH_ENTRYPOINT.is_file(), "missing docker-entrypoint.sh"
    entry = ORCH_ENTRYPOINT.read_text()
    assert "run_migrations" in entry, "entrypoint must run Alembic migrations before serving"
    assert 'exec "$@"' in entry, "entrypoint must exec the service as PID-forwarding command"


def test_orchestrator_binds_container_interface() -> None:
    text = ORCH_DOCKERFILE.read_text()
    # The container override binds all interfaces so the published port reaches
    # the app; the native default stays loopback (config-and-secrets.md 4.5).
    assert "SOTTO_ORCH_HOST=0.0.0.0" in text
    assert "EXPOSE 8000" in text


def test_orchestrator_image_carries_the_eval_comparison() -> None:
    """The image ships the packaged comparison and names its directory (#418).

    The image installs the project, so the server cannot rely on finding ``eval/``
    beside its source; ``SOTTO_EVAL_DATA_DIR`` must point at the copied directory, or
    every model reads as not evaluated.
    """
    text = ORCH_DOCKERFILE.read_text()
    assert "COPY eval/comparison ./eval/comparison" in text
    assert "SOTTO_EVAL_DATA_DIR=/app/eval" in text
    assert (SERVER / "orchestrator" / "eval" / "comparison" / "v1" / "comparison.json").is_file()


def test_orchestrator_has_dockerignore_excluding_local_state() -> None:
    assert ORCH_DOCKERIGNORE.is_file(), "orchestrator needs a .dockerignore"
    ignore = ORCH_DOCKERIGNORE.read_text()
    for pattern in (".env", ".venv", "data", "secrets"):
        assert pattern in ignore, f".dockerignore must exclude {pattern}"


# --- no image embeds a secret ----------------------------------------------

# Substrings that would indicate a baked-in secret. Public config (bind host,
# model tags, relay URL) is fine; a private key, a concrete password, or a bearer
# token is not (config-and-secrets.md 5).
SECRET_MARKERS = (
    "-----BEGIN",
    "IROH_SECRET_KEY=",
    "POSTGRES_PASSWORD=",
    "SOTTO_OLLAMA_API_KEY=",
    "DATABASE_URL=postgresql",
)


@pytest.mark.parametrize(
    "artifact",
    [*ALL_DOCKERFILES, *ALL_ENTRYPOINTS],
    ids=lambda p: f"{p.parent.name}/{p.name}",
)
def test_no_baked_secret(artifact: Path) -> None:
    if not artifact.is_file():
        pytest.skip(f"{artifact} not present")
    text = artifact.read_text()
    for marker in SECRET_MARKERS:
        assert marker not in text, f"{artifact} appears to bake a secret: {marker}"


# --- no em dashes in build tooling -----------------------------------------


@pytest.mark.parametrize(
    "artifact",
    [*ALL_DOCKERFILES, *ALL_ENTRYPOINTS, ORCH_DOCKERIGNORE, IMAGES_WORKFLOW],
    ids=lambda p: f"{p.parent.name}/{p.name}",
)
def test_no_em_dashes(artifact: Path) -> None:
    if not artifact.is_file():
        pytest.skip(f"{artifact} not present")
    assert "—" not in artifact.read_text(), f"em dash in {artifact}"


# --- CI builds all three and smoke-tests the orchestrator ------------------


def test_ci_workflow_builds_all_three_and_smokes_health() -> None:
    assert IMAGES_WORKFLOW.is_file(), "missing .github/workflows/docker-images.yml"
    spec = yaml.safe_load(IMAGES_WORKFLOW.read_text())
    # PyYAML parses the bare ``on:`` key as boolean True; assert on either form.
    assert spec.get("on") or spec.get(True), "workflow must declare triggers"
    text = IMAGES_WORKFLOW.read_text()
    for context in ("server/orchestrator", "server/tts", "server/stt", "sidecar"):
        assert context in text, f"workflow must build the {context} image"
    assert "/health" in text, "workflow must smoke-test the orchestrator /health endpoint"


def test_ci_workflow_is_safe_to_run_twice_on_one_docker_daemon() -> None:
    """Image tags, the smoke container, and its port are per run, never fixed.

    Two Linux runners share one Docker daemon, so a fixed ``:ci`` tag would let a
    concurrent run smoke-test or delete the other run's image, a fixed container
    name would collide, and a fixed ``8000:8000`` would fail the second bring-up.
    """
    spec = yaml.safe_load(IMAGES_WORKFLOW.read_text())
    job = spec["jobs"]["build"]
    assert "github.run_id" in job["env"]["RUN_TAG"]
    assert "github.run_attempt" in job["env"]["RUN_TAG"]

    tags = [
        step["with"]["tags"]
        for step in job["steps"]
        if step.get("uses", "").startswith("docker/build-push-action")
    ]
    assert len(tags) == 4
    for tag in tags:
        assert "github.run_id" in tag and "github.run_attempt" in tag, tag
        assert not tag.endswith(":ci"), f"fixed image tag {tag!r}"

    script = "\n".join(step.get("run", "") for step in job["steps"])
    assert ":ci " not in script and ":ci\n" not in script, "a fixed :ci tag survives"
    assert "--name orch-smoke " not in script, "the smoke container name must be per run"
    assert "orch-smoke-$RUN_TAG" in script
    assert "8000:8000" not in script, "publish an ephemeral host port"
    assert "docker port" in script, "read the ephemeral port back"
    assert "127.0.0.1:8000" not in script

    teardown = [s for s in job["steps"] if "rmi" in s.get("run", "")]
    assert teardown, "the run's images must be removed so the shared daemon's disk stays bounded"
    assert teardown[-1].get("if") == "always()"
    assert "docker rm -f" in teardown[-1]["run"]
