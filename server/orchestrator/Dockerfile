# syntax=docker/dockerfile:1

# SOTTO orchestrator image.
#
# Builds the FastAPI service with uv, runs Alembic migrations against the
# configured DATABASE_URL on start (config-and-secrets.md section 8: the schema
# is brought to head before the service serves traffic), then serves the
# OpenAI-compatible API. All configuration is env-driven; no secret is baked in.
# The Postgres driver ships in the image so the container variant reaches the db
# service; the native SQLite default needs no extra system package.

FROM python:3.13-slim AS runtime

# The Postgres extra installs plain psycopg (pure Python), which loads the system
# libpq at runtime rather than bundling its own. Install the distro libpq5 so the
# OS patches the TLS stack; ca-certificates backs outbound TLS. The SQLite default
# needs neither, so this only matters on the container Postgres path.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libpq5 ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# uv is copied from its published image. Pinning the tag keeps the build
# reproducible without pulling uv over the network at build time.
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /uvx /usr/local/bin/

# UV_COMPILE_BYTECODE speeds first request; UV_LINK_MODE=copy avoids hardlink
# warnings across the cache mount; the project venv lives at a fixed path on PATH.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# Resolve dependencies first, in their own cached layer, so a source-only change
# does not reinstall the world. The lockfile is authoritative (--frozen). The
# postgres extra pulls plain psycopg, a pure-Python wheel that links the libpq5
# installed above at runtime, so no build toolchain is baked into the image.
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-project --no-dev --extra postgres

# Now the source, then install the project itself into the same venv.
COPY src ./src
COPY migrations ./migrations
# The packaged evaluation data the server reads for its recommended model and the
# per-model verdicts (#418). Only the comparison is read at runtime; the baselines,
# judging and tuning trees are inputs to building it. SOTTO_EVAL_DATA_DIR names the
# directory outright rather than relying on the installed package sitting beside it.
COPY eval/comparison ./eval/comparison
ENV SOTTO_EVAL_DATA_DIR=/app/eval
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --extra postgres

# Container bind override: publish on all interfaces so the mapped port reaches
# the app. The native default is loopback (config-and-secrets.md section 4.5);
# only the container opts into a public bind. Port matches the compose mapping.
ENV SOTTO_ORCH_HOST=0.0.0.0 \
    SOTTO_ORCH_PORT=8000

LABEL org.opencontainers.image.title="sotto-orchestrator" \
      org.opencontainers.image.description="SOTTO FastAPI orchestrator exposing an OpenAI-compatible surface" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later"

EXPOSE 8000

# Liveness only: /health never touches the model backend, so it reflects that the
# process is up regardless of whether Ollama is reachable.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health').status == 200 else 1)"]

COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

# Drop privileges: the request/model path and the start-up migration run as an
# unprivileged user, not root, so a code-execution bug in the served surface does
# not yield uid 0 inside the container. /app (the source and the venv) is owned by
# the user so it can read the installed project; the shared /run/sotto socket dir
# is a bind mount whose ownership comes from the host, and the orchestrator only
# connects to (never creates) the sidecar socket there.
RUN useradd --system --uid 10001 --create-home --home-dir /home/sotto sotto \
    && chown -R sotto:sotto /app
USER sotto

# The entrypoint migrates to head, then execs the service so signals reach it.
ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["sotto-orchestrator"]
