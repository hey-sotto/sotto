# syntax=docker/dockerfile:1

# SOTTO iroh sidecar image.
#
# One Rust binary owns the iroh endpoint and the node identity and exposes a
# local control socket (transport.md, config-and-secrets.md section 4.6). On the
# Mac it runs natively and is not containerized; this image is for the Linux +
# NVIDIA stack, where the sidecar runs as its own container and shares its Unix
# socket with the orchestrator over a volume.
#
# The identity secret key and the peer trust store are never baked into the
# image: they are mounted read-only at runtime and their paths are injected via
# config (config-and-secrets.md sections 5, 12). The build pins the crate graph
# with --locked so the image matches Cargo.lock (iroh is pinned to =1.0.1).

FROM rust:1-slim-bookworm AS build
WORKDIR /src
# The build needs no system libs beyond the toolchain: iroh uses rustls, so no
# OpenSSL headers are required. Copy the manifest and sources, then build the
# release binary against the locked graph.
COPY Cargo.toml Cargo.lock ./
COPY src ./src
RUN cargo build --release --locked --bin sotto-sidecar

FROM debian:bookworm-slim AS runtime
# CA roots for reaching an HTTPS relay when a direct path cannot be punched.
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY --from=build /src/target/release/sotto-sidecar /usr/local/bin/sotto-sidecar

# Socket and state defaults for the container path; the compose file overrides
# the socket to the shared volume, and mounts the secret key and trust store.
ENV SOTTO_SIDECAR_SOCKET=/run/sotto/iroh.sock \
    SOTTO_SIDECAR_STATE_DIR=/run/sotto

# Drop privileges: the sidecar owns the node identity and a local socket, no root
# capability. It creates the socket under /run/sotto, so that directory is created
# and owned by the same uid the orchestrator image uses (10001). On the Linux path
# /run/sotto is a shared named volume Docker seeds from this image's ownership, so
# both containers (same uid) can create and dial the socket without root.
RUN useradd --system --uid 10001 --create-home --home-dir /home/sotto sotto \
    && mkdir -p /run/sotto \
    && chown -R sotto:sotto /run/sotto
USER sotto

ENTRYPOINT ["sotto-sidecar"]
# Home node role: accept authenticated peers and bridge them to the orchestrator.
CMD ["listen"]
