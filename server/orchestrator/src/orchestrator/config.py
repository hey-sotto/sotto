"""Typed configuration for the orchestrator.

This is the single env-driven settings layer described in
docs/specs/config-and-secrets.md. A native macOS run with no ``.env`` boots a
safe, local-only posture: SQLite store, loopback binds, host-native Ollama. The
container variants override these values through the environment.

Precedence, highest first (the pydantic-settings default, matching section 2 of
the spec):

1. a real environment variable already set in the process,
2. a variable loaded from a ``.env`` file in the working directory,
3. the documented default below.

Secrets are never placed here as literals. The only secret-bearing value the
orchestrator reads is the optional Postgres password embedded in
``DATABASE_URL``; :meth:`Settings.redacted_summary` masks it so the settings can
be logged safely. The iroh identity key is a sidecar concern referenced by path,
not a value this process holds.
"""

from __future__ import annotations

from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# The log levels the spec (section 4.7) pins for both the orchestrator and the
# sidecar. ``trace`` collapses onto Python's ``DEBUG`` at the logging boundary.
type LogLevel = Literal["trace", "debug", "info", "warn", "error"]


class Settings(BaseSettings):
    """Orchestrator configuration resolved from the environment.

    Field defaults are the native macOS zero-config posture (section 10 and 11 of
    the config-and-secrets spec). Unknown keys in a shared ``.env`` (for example
    the sidecar's ``SOTTO_IROH_*`` variables) are ignored so the orchestrator can
    read the same ``.env`` the rest of the server stack uses.
    """

    model_config = SettingsConfigDict(
        env_prefix="SOTTO_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # Allow ``model_*`` field names without tripping pydantic's protected
        # namespace guard; these are model-tag knobs, not pydantic internals.
        protected_namespaces=(),
    )

    # --- Model engine. Unprefixed by design; do not rename. --------------------
    # Native default is loopback (host-native Ollama over Metal). The
    # .env.example ships the compose-oriented host.docker.internal value; the two
    # diverge on purpose. See config-and-secrets spec sections 10 and 11.
    ollama_host: str = Field(
        default="http://127.0.0.1:11434",
        validation_alias="OLLAMA_HOST",
    )

    # --- Datastore. Unprefixed by design; do not rename. -----------------------
    database_url: str = Field(
        default="sqlite+aiosqlite:///./data/sotto.db",
        validation_alias="DATABASE_URL",
    )

    # --- Model tags per tier ---------------------------------------------------
    model_fast: str = "gemma4:26b-moe"
    model_quality: str = "gemma4:31b"
    embed_model: str = "nomic-embed-text"

    # --- Speech services -------------------------------------------------------
    stt_host: str = "http://127.0.0.1:8001"
    stt_model: str = "parakeet-v3"
    tts_host: str = "http://127.0.0.1:8880"
    tts_voice: str = "af_heart"

    # --- Orchestrator bind -----------------------------------------------------
    orch_host: str = "127.0.0.1"
    orch_port: int = 8000

    # --- iroh sidecar (orchestrator only needs the local socket path) ----------
    sidecar_socket: str = "./run/iroh.sock"

    # --- Logging ---------------------------------------------------------------
    log_level: LogLevel = "info"

    def redacted_summary(self) -> dict[str, str]:
        """Return a log-safe mapping of every setting.

        Any password embedded in a URL value (the Postgres password in
        ``DATABASE_URL`` is the only secret the orchestrator reads today) is
        masked. Redaction is applied to every field, so a credential that later
        appears in another URL-shaped value cannot leak. Log this instead of the
        raw settings object so a password can never reach the logs.

        Returns:
            A mapping of field name to stringified, secret-masked value.
        """
        return {name: _redact_url(str(getattr(self, name))) for name in type(self).model_fields}


def _redact_url(value: str) -> str:
    """Mask the password in a ``scheme://user:password@host`` URL.

    The value is parsed as a URL and the password segment, if present, is
    replaced by ``***``. The last ``@`` separates credentials from the host, so
    a percent-encoded ``@`` inside the password cannot leak a fragment. Values
    that are not credential-bearing URLs (plain strings, SQLite paths, ports) are
    returned unchanged.

    Arguments:
        value: A stringified setting that may be a URL carrying credentials.

    Returns:
        The value with any URL password replaced by ``***``.
    """
    parts = urlsplit(value)
    if not parts.password:
        return value
    host = parts.hostname or ""
    if parts.port is not None:
        host = f"{host}:{parts.port}"
    netloc = f"{parts.username or ''}:***@{host}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
