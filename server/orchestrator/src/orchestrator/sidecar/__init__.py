# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""The orchestrator-side sidecar client.

The orchestrator reaches the iroh transport only through the Rust sidecar's
local control socket (docs/specs/transport.md). This package is that client:
:class:`SidecarClient` for the control channel and data tunnels, the typed wire
models, and the error taxonomy.
"""

from __future__ import annotations

from orchestrator.sidecar.client import ControlStream, DataTunnel, SidecarClient, SyncStream
from orchestrator.sidecar.errors import (
    SidecarAlpnMismatchError,
    SidecarError,
    SidecarProtocolError,
    SidecarRPCError,
    SidecarTimeoutError,
    SidecarUnavailableError,
)
from orchestrator.sidecar.models import (
    ControlAttachInfo,
    HelloResult,
    NodeAddr,
    NodeInfo,
    RevokeResult,
    SidecarEvent,
    Status,
    TrustPeer,
    TunnelInfo,
)

__all__ = [
    "ControlAttachInfo",
    "ControlStream",
    "DataTunnel",
    "HelloResult",
    "NodeAddr",
    "NodeInfo",
    "RevokeResult",
    "SidecarAlpnMismatchError",
    "SidecarClient",
    "SidecarError",
    "SidecarEvent",
    "SidecarProtocolError",
    "SidecarRPCError",
    "SidecarTimeoutError",
    "SidecarUnavailableError",
    "Status",
    "SyncStream",
    "TrustPeer",
    "TunnelInfo",
]
