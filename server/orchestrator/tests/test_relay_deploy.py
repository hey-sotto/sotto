# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Deploy and documentation consistency tests for the self-hostable iroh relay.

Issue #15 stands up a self-hostable relay in ``deploy/compose.linux-nvidia.yml``
and documents both it and the free n0 community relay. There is no Python code
that consumes relay config (the Rust ``sotto-sidecar`` owns and enforces it, see
``sidecar/src/config.rs``), so these tests guard the deploy artifacts and the
governing docs against drift:

- the compose ``relay`` service exists, runs the upstream ``iroh-relay`` image
  pinned to the same iroh version the sidecar pins, publishes its port, and
  persists state on a named volume (transport.md sections 6.1, 10),
- ``docs/specs/transport.md`` section 6.2 documents the three relay modes and
  the "url required when mode = custom" rule, and that rule is what the sidecar
  actually enforces,
- ``deploy/README.md`` documents both the self-hosted and the community relay
  paths and states the no-public-endpoint invariant plainly (6.3),
- ``server/.env.example`` and ``docs/specs/config-and-secrets.md`` agree on the
  single relay URL variable, ``SOTTO_IROH_RELAY_URL``, introducing no new name.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
COMPOSE_FILE = REPO_ROOT / "deploy" / "compose.linux-nvidia.yml"
DEPLOY_README = REPO_ROOT / "deploy" / "README.md"
TRANSPORT_SPEC = REPO_ROOT / "docs" / "specs" / "transport.md"
CONFIG_SPEC = REPO_ROOT / "docs" / "specs" / "config-and-secrets.md"
ENV_EXAMPLE = REPO_ROOT / "server" / ".env.example"
SIDECAR_CONFIG = REPO_ROOT / "sidecar" / "src" / "config.rs"
SIDECAR_CARGO = REPO_ROOT / "sidecar" / "Cargo.toml"

RELAY_URL_VAR = "SOTTO_IROH_RELAY_URL"


def _section(text: str, heading: str, next_heading: str) -> str:
    """Return the slice of ``text`` between ``heading`` and ``next_heading``.

    Arguments:
        text: The full markdown document.
        heading: The exact heading line that opens the section.
        next_heading: The exact heading line that closes it.
    """
    start = text.index(heading)
    end = text.index(next_heading, start + len(heading))
    return text[start:end]


def _sidecar_iroh_minor() -> str:
    """Return the ``major.minor`` iroh version the sidecar Cargo.toml pins."""
    cargo = SIDECAR_CARGO.read_text(encoding="utf-8")
    match = re.search(r'^iroh\s*=\s*"=?(\d+)\.(\d+)\.\d+"', cargo, re.MULTILINE)
    assert match is not None, "sidecar Cargo.toml must pin an exact iroh version"
    return f"{match.group(1)}.{match.group(2)}"


def _relay_service() -> dict:
    """Return the parsed ``relay`` service block from the Linux/NVIDIA compose."""
    compose = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))
    services = compose.get("services", {})
    assert "relay" in services, "deploy compose must define a `relay` service"
    return services["relay"]


def _relay_mode_valid(mode: str, url: str | None) -> bool:
    """Encode the transport.md 6.2 relay-mode contract for validation.

    ``default`` and ``disabled`` ignore ``url``; ``custom`` requires a non-empty
    ``url``. This mirrors the rule the Rust sidecar enforces in ``config.rs``.

    Arguments:
        mode: One of ``default``, ``custom``, or ``disabled``.
        url: The configured relay URL, or ``None`` when unset.
    """
    if mode not in {"default", "custom", "disabled"}:
        return False
    if mode == "custom":
        return bool(url)
    return True


# --- AC1: the relay compose service --------------------------------------------


def test_compose_defines_relay_service_with_pinned_image() -> None:
    """The relay runs the upstream iroh-relay image pinned to a concrete tag."""
    relay = _relay_service()
    image = relay["image"]
    repository, _, tag = image.partition(":")

    assert repository == "n0computer/iroh-relay"
    assert tag, "the relay image must be pinned to an explicit tag, not floating"
    assert tag != "latest", "the relay image tag must not float on `latest`"
    assert re.fullmatch(r"v\d+\.\d+\.\d+", tag), f"expected a semver tag, got {tag!r}"


def test_relay_image_tag_matches_sidecar_iroh_pin() -> None:
    """The relay image version tracks the iroh version the sidecar pins.

    AC1 requires the image tag to match the iroh target version. The sidecar's
    ``Cargo.toml`` is the single source of that version, so the two must agree
    on ``major.minor`` or a future iroh bump silently desyncs the relay.
    """
    tag = _relay_service()["image"].partition(":")[2]
    tag_minor = ".".join(tag.lstrip("v").split(".")[:2])
    assert tag_minor == _sidecar_iroh_minor()


def test_relay_service_publishes_a_port_and_persists_state() -> None:
    """The relay publishes its listen port and mounts a named volume for state."""
    compose = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))
    relay = compose["services"]["relay"]

    assert relay.get("ports"), "the relay must publish its listen port"

    mounts = relay.get("volumes", [])
    assert mounts, "the relay must persist state on a named volume or bind mount"
    named_volumes = set(compose.get("volumes", {}) or {})
    mounted_named = {m.split(":", 1)[0] for m in mounts if m.split(":", 1)[0] in named_volumes}
    assert mounted_named, "the relay's state mount must be a declared named volume"


def test_relay_ci_override_publishes_no_host_port() -> None:
    """The CI override unpublishes the relay so two runs can share one daemon.

    The base file maps ``3340:3340``; Compose appends list fields across files, so
    the override needs ``ports: !reset []`` (the same trick as
    ``server/docker-compose.ci.yml``). The text is checked rather than parsed
    because PyYAML refuses the ``!reset`` tag.
    """
    override = REPO_ROOT / "deploy" / "compose.relay-ci.yml"
    assert override.is_file(), "the relay CI override must exist"
    text = override.read_text(encoding="utf-8")
    assert re.search(r"^  relay:\n    ports: !reset \[\]$", text, re.MULTILINE)
    assert "3340:" not in re.sub(r"^\s*#.*$", "", text, flags=re.MULTILINE)


def test_relay_service_healthchecks_over_container_loopback() -> None:
    """The relay self-probes ``/healthz`` from inside the container over loopback.

    A host-port probe of the relay was fragile under the CI runner's
    host-networking plus Docker-out-of-Docker topology (issue #274): the runner
    shares the host network namespace and reaches the relay only through a
    published port, so IPv6 ``localhost`` resolution and IPv4 DNAT quirks made
    ``curl localhost:3340/healthz`` from the runner time out even though the
    relay was healthy. A compose healthcheck runs inside the relay container
    against ``127.0.0.1``, immune to all of that, and CI waits for the container
    to report healthy instead. The upstream image is busybox-based (it ships
    ``wget``, not ``curl``), so the check must use a tool the image actually has.
    """
    relay = _relay_service()
    healthcheck = relay.get("healthcheck")
    assert healthcheck, "the relay service must define a healthcheck"

    test = healthcheck["test"]
    joined = " ".join(test) if isinstance(test, list) else str(test)
    # Probes the health endpoint over container loopback, never a host address.
    assert "/healthz" in joined, "the healthcheck must probe the /healthz endpoint"
    assert "127.0.0.1" in joined, "the healthcheck must run over container loopback"
    # busybox `wget` ships in the image; `curl` does not.
    assert "wget" in joined, "the healthcheck must use wget (the image has no curl)"


# --- AC3: the three relay modes are documented and internally consistent -------


def test_transport_spec_documents_three_relay_modes() -> None:
    """transport.md 6.2 documents default, custom, and disabled with the url rule."""
    spec = TRANSPORT_SPEC.read_text(encoding="utf-8")
    section = _section(spec, "### 6.2 Default and configuration", "### 6.3")

    for mode in ("default", "custom", "disabled"):
        assert f'"{mode}"' in section, f"mode {mode!r} must be documented in 6.2"
    assert 'required when mode = "custom"' in section


def test_custom_relay_mode_with_empty_url_is_invalid() -> None:
    """A ``custom`` example with an empty url is invalid; the others are valid."""
    assert _relay_mode_valid("default", "") is True
    assert _relay_mode_valid("default", None) is True
    assert _relay_mode_valid("disabled", "") is True
    assert _relay_mode_valid("custom", "https://relay.sotto.example") is True
    # The invalid case AC3 calls out explicitly.
    assert _relay_mode_valid("custom", "") is False
    assert _relay_mode_valid("custom", None) is False


def test_sidecar_enforces_custom_requires_url() -> None:
    """The documented invalid case is what the sidecar actually rejects.

    The Python contract above only has teeth if the enforcing component agrees.
    The Rust sidecar bails when ``mode = "custom"`` carries no ``url``; assert
    that enforcement is present so the docs and code cannot drift apart.
    """
    config = SIDECAR_CONFIG.read_text(encoding="utf-8")
    assert "RelayMode::Custom" in config
    assert "url is required when" in config or "relay.url is required" in config


# --- AC4 / AC5: deploy/README documents both paths and the invariant -----------


def test_deploy_readme_documents_both_relay_paths() -> None:
    """README documents the self-hosted relay and the free n0 community relay."""
    readme = DEPLOY_README.read_text(encoding="utf-8")

    # (a) self-hosted: SOTTO_IROH_RELAY_URL plus the custom mode config keys.
    # Match the TOML `url` key assignment, not the bare substring (which also
    # appears inside SOTTO_IROH_RELAY_URL and every https URL) so this has teeth.
    assert RELAY_URL_VAR in readme
    assert 'mode = "custom"' in readme
    assert re.search(r"^\s*url\s*=", readme, re.MULTILINE)

    # (b) community relay: leave SOTTO_IROH_RELAY_URL empty to use n0's relays.
    assert re.search(r"n0\b", readme), "the free n0 community relay path must be documented"
    assert re.search(r"empty|leav\w*\s+.*empty|unset", readme, re.IGNORECASE)


def test_deploy_readme_states_no_public_endpoint_invariant() -> None:
    """README states the relay forwards ciphertext only and holds no secret key.

    transport.md 6.3: the relay cannot decrypt or impersonate, and the Mac
    reaches it via an outbound, Mac-initiated connection, never an inbound port.
    """
    readme = DEPLOY_README.read_text(encoding="utf-8").lower()

    assert "ciphertext" in readme
    assert "secret key" in readme or "node secret" in readme
    assert "outbound" in readme
    assert "no public" in readme or "no inbound" in readme


# --- AC6: one relay URL variable, consistent across env example and spec -------


def test_env_example_and_spec_agree_on_relay_url_variable() -> None:
    """Both files reference SOTTO_IROH_RELAY_URL and default it empty."""
    env = ENV_EXAMPLE.read_text(encoding="utf-8")
    config_spec = CONFIG_SPEC.read_text(encoding="utf-8")

    assert RELAY_URL_VAR in env
    assert RELAY_URL_VAR in config_spec
    # The committed default is empty (use the n0 community relays out of the box).
    assert re.search(rf"^{RELAY_URL_VAR}=\s*$", env, re.MULTILINE)


def test_no_relay_url_variable_other_than_the_canonical_one() -> None:
    """No new relay-URL variable name is introduced beyond SOTTO_IROH_RELAY_URL.

    AC6 forbids a second name for the same knob. Scan the docs and deploy files
    for any ``SOTTO_*RELAY*`` environment variable and assert the only one is the
    canonical ``SOTTO_IROH_RELAY_URL``.
    """
    haystacks = [
        ENV_EXAMPLE.read_text(encoding="utf-8"),
        CONFIG_SPEC.read_text(encoding="utf-8"),
        DEPLOY_README.read_text(encoding="utf-8"),
        COMPOSE_FILE.read_text(encoding="utf-8"),
    ]
    found = set()
    for text in haystacks:
        found.update(re.findall(r"SOTTO_[A-Z0-9_]*RELAY[A-Z0-9_]*", text))

    assert found == {RELAY_URL_VAR}, f"unexpected relay env var names: {found - {RELAY_URL_VAR}}"
