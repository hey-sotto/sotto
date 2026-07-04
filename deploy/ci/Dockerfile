# syntax=docker/dockerfile:1

# SOTTO CI stand-in image (Phase 5 golden path, issue #89).
#
# A deterministic stand-in for the three backends that would otherwise need a
# model or a GPU (the Ollama model engine and the two speech services), so the
# golden-path compose bring-up runs on a stock CI runner. One image, three roles,
# selected at runtime by STANDIN_ROLE (see stand_in.py). It is stdlib only, so it
# builds in seconds and pulls no dependency.
#
# This is a test fixture, never a production image. The real service images are
# built and validated by .github/workflows/docker-images.yml; the real full
# install on each deploy path is test:hardware (docs/specs/testing.md section 8).

FROM python:3.13-slim

WORKDIR /app
COPY stand_in.py /app/stand_in.py

# Role and port are injected by the compose override; the defaults serve the
# model role on Ollama's port so the image is runnable on its own.
ENV STANDIN_ROLE=model \
    STANDIN_PORT=11434

LABEL org.opencontainers.image.title="sotto-ci-stand-in" \
      org.opencontainers.image.description="Deterministic CI stand-in for SOTTO's model and speech backends" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later"

# Drop privileges: the stand-in serves stdlib HTTP on a high port and needs no
# root capability, so run it as an unprivileged user like the real service images.
RUN useradd --system --uid 10001 --create-home --home-dir /home/sotto sotto
USER sotto

ENTRYPOINT ["python", "/app/stand_in.py"]
