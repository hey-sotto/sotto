# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Contract test: the two Compose stacks match the config-and-secrets spec.

`docs/specs/config-and-secrets.md` section 10 is the alignment contract between
the orchestrator's environment variables and what the Compose files inject. This
test parses both stacks and asserts that contract so a drift in either file (or a
committed secret) fails the required gate rather than surfacing at deploy time.

It reads the repository's real Compose files, so it lives with the orchestrator
gate but governs `server/docker-compose.yml` and `deploy/compose.linux-nvidia.yml`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
MAC_COMPOSE = REPO_ROOT / "server" / "docker-compose.yml"
LINUX_COMPOSE = REPO_ROOT / "deploy" / "compose.linux-nvidia.yml"

# The Unix socket the orchestrator uses to reach the iroh sidecar. Both stacks
# expose it at the same in-container path (spec section 10, SOTTO_SIDECAR_SOCKET).
SOCKET_PATH = "/run/sotto/iroh.sock"
SOCKET_DIR = "/run/sotto"


def _load(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text())


@pytest.fixture(scope="module")
def mac() -> dict[str, Any]:
    return _load(MAC_COMPOSE)


@pytest.fixture(scope="module")
def linux() -> dict[str, Any]:
    return _load(LINUX_COMPOSE)


def _ports(service: dict[str, Any]) -> list[str]:
    return [str(p) for p in service.get("ports", [])]


def _env_file_paths(service: dict[str, Any]) -> list[str]:
    """Normalize `env_file` to the list of referenced paths (short or long form)."""
    raw = service.get("env_file", [])
    if isinstance(raw, str):
        raw = [raw]
    paths: list[str] = []
    for entry in raw:
        paths.append(entry if isinstance(entry, str) else entry.get("path", ""))
    return paths


def _volume_targets(service: dict[str, Any]) -> list[str]:
    """Return the container-side target of each short-form volume mount."""
    targets: list[str] = []
    for vol in service.get("volumes", []):
        if isinstance(vol, str):
            # "source:target" or "source:target:ro"
            parts = vol.split(":")
            if len(parts) >= 2:
                targets.append(parts[1])
        else:
            targets.append(vol.get("target", ""))
    return targets


# --- OLLAMA_HOST differs per stack; everything else is shared. ----------------


def test_mac_ollama_host_targets_host_native_metal(mac: dict[str, Any]) -> None:
    env = mac["services"]["orchestrator"]["environment"]
    assert env["OLLAMA_HOST"] == "http://host.docker.internal:11434"


def test_linux_ollama_host_targets_in_container_service(linux: dict[str, Any]) -> None:
    env = linux["services"]["orchestrator"]["environment"]
    assert env["OLLAMA_HOST"] == "http://ollama:11434"


@pytest.fixture(params=["mac", "linux"])
def compose(
    request: pytest.FixtureRequest, mac: dict[str, Any], linux: dict[str, Any]
) -> dict[str, Any]:
    return mac if request.param == "mac" else linux


def test_orchestrator_binds_all_interfaces(compose: dict[str, Any]) -> None:
    # The published 8000:8000 mapping only works if the app binds 0.0.0.0 inside
    # the container (spec section 4.5). The native default is loopback.
    env = compose["services"]["orchestrator"]["environment"]
    assert env["SOTTO_ORCH_HOST"] == "0.0.0.0"


def test_orchestrator_turns_tools_on_and_passes_the_search_backend(
    compose: dict[str, Any],
) -> None:
    # The orchestrator defaults tool dispatch off, so every deployment opts in
    # (spec section 4.9). The SearXNG URL is passed through from the shell or .env;
    # an empty value is read as unset, which withholds web_search.
    env = compose["services"]["orchestrator"]["environment"]
    assert str(env["SOTTO_TOOLS_ENABLED"]) == "1"
    assert env["SOTTO_SEARXNG_URL"] == "${SOTTO_SEARXNG_URL:-}"


def test_orchestrator_dials_speech_services_by_name(compose: dict[str, Any]) -> None:
    # The .env.example loopback defaults do not resolve between containers; the
    # orchestrator must dial the sibling services by name (spec section 10).
    env = compose["services"]["orchestrator"]["environment"]
    assert env["SOTTO_TTS_HOST"] == "http://tts:8880"
    assert env["SOTTO_STT_HOST"] == "http://stt:8001"
    # whisper.cpp takes multipart only: a streamed raw body would be a 415.
    assert str(env["SOTTO_STT_STREAM"]) == "0"


def test_orchestrator_database_url_is_postgres_and_uninterpolated_secret(
    compose: dict[str, Any],
) -> None:
    env = compose["services"]["orchestrator"]["environment"]
    url = env["DATABASE_URL"]
    assert url.startswith("postgresql")
    assert "@db:5432/sotto" in url
    # The password must be an interpolated secret, never a committed literal.
    assert "${POSTGRES_PASSWORD" in url


def test_orchestrator_loads_optional_env_file(compose: dict[str, Any]) -> None:
    # Spec section 10: non-container values (log level, model tags, sidecar knobs)
    # arrive via env_file. It must be optional so a fresh clone with no .env still
    # boots on defaults (spec section 11).
    orch = compose["services"]["orchestrator"]
    assert ".env" in _env_file_paths(orch)
    for entry in orch["env_file"]:
        if isinstance(entry, dict) and entry.get("path") == ".env":
            assert entry.get("required") is False


def test_orchestrator_has_liveness_healthcheck(compose: dict[str, Any]) -> None:
    hc = compose["services"]["orchestrator"]["healthcheck"]
    test = hc["test"]
    joined = " ".join(test) if isinstance(test, list) else str(test)
    assert "/health" in joined


def test_orchestrator_reaches_sidecar_over_socket(compose: dict[str, Any]) -> None:
    orch = compose["services"]["orchestrator"]
    assert orch["environment"]["SOTTO_SIDECAR_SOCKET"] == SOCKET_PATH
    assert SOCKET_DIR in _volume_targets(orch)


def test_published_ports_match_the_dialed_urls(compose: dict[str, Any]) -> None:
    services = compose["services"]
    assert "8000:8000" in _ports(services["orchestrator"])
    assert "8880:8880" in _ports(services["tts"])
    assert "8001:8001" in _ports(services["stt"])


def test_db_password_is_never_a_committed_literal(compose: dict[str, Any]) -> None:
    env = compose["services"]["db"]["environment"]
    assert "${POSTGRES_PASSWORD" in env["POSTGRES_PASSWORD"]


# --- Sidecar placement differs by stack. --------------------------------------


def test_mac_stack_has_no_sidecar_container(mac: dict[str, Any]) -> None:
    # On the Mac the sidecar runs natively (mac-app supervises it); the
    # orchestrator only bind-mounts its socket directory (spec section 10).
    assert "sidecar" not in mac["services"]
    assert SOCKET_DIR in _volume_targets(mac["services"]["orchestrator"])


def test_linux_stack_runs_sidecar_as_a_container(linux: dict[str, Any]) -> None:
    # The full in-container stack owns the iroh Endpoint in its own service, with
    # the identity secret and trust store mounted (spec section 10, section 4.6).
    services = linux["services"]
    assert "sidecar" in services
    sidecar = services["sidecar"]
    env = sidecar["environment"]
    assert env["SOTTO_SIDECAR_SOCKET"] == SOCKET_PATH
    # The identity key and trust store keep their canonical basenames from
    # .env.example (node secret `iroh_secret.key`, JSON allowlist `trust.json`),
    # under the read-only mount directories (spec sections 4.6, 6).
    assert env["SOTTO_IROH_SECRET_KEY_FILE"] == "/secrets/iroh_secret.key"
    assert env["SOTTO_TRUST_STORE"] == "/config/trust.json"
    # Secret and trust store are mounted read-only, never baked into the image.
    ro_mounts = [v for v in sidecar.get("volumes", []) if isinstance(v, str) and v.endswith(":ro")]
    assert ro_mounts, "sidecar must mount its secret and trust store read-only"
    # Orchestrator and sidecar share the socket directory and order startup.
    assert SOCKET_DIR in _volume_targets(sidecar)
    assert "sidecar" in services["orchestrator"].get("depends_on", {})
