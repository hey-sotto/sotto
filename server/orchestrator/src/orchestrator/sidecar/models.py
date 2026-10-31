# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Typed models for the sidecar control protocol (docs/specs/transport.md).

These are Pydantic models so they share the validation and serialization
conventions of the rest of the orchestrator's HTTP surface and can be handed
straight to the API layer. Every model ignores unknown fields: the contract
allows new optional fields to appear without a protocol bump (transport spec
section 2.3), so an older client must tolerate a newer sidecar.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _Frame(BaseModel):
    """Base for wire models: ignore unknown fields for forward compatibility."""

    model_config = ConfigDict(extra="ignore")


class HelloResult(_Frame):
    """The result of the ``hello`` handshake (transport spec 2.5).

    Arguments:
        protocol_version: The single version both sides agreed to use.
        role: This sidecar's role, ``listen`` or ``dial``.
        node_id: This sidecar's own NodeId, lowercase hex.
        sidecar_version: The sidecar binary version.
        tcp_port: Non-zero only for the Android in-process loopback case; the
            port future data connections use.
    """

    protocol_version: int
    role: str
    node_id: str
    sidecar_version: str
    tcp_port: int = 0


class NodeAddr(_Frame):
    """A NodeId plus the hints needed to reach it (transport spec 2.7).

    Arguments:
        node_id: The NodeId, lowercase hex.
        relay_url: The relay URL, if a relay is configured.
        direct_addresses: Known direct socket addresses (hints, not requirements).
    """

    node_id: str
    relay_url: str | None = None
    direct_addresses: list[str] = Field(default_factory=list)


class NodeInfo(_Frame):
    """The result of ``node.info`` (transport spec 2.7).

    Arguments:
        node_id: This node's NodeId, lowercase hex.
        node_addr: This node's reachable address.
        ticket: A shareable base32 ticket bundling the NodeId and hints. The spec
            lists it; a sidecar that does not mint tickets omits it.
    """

    node_id: str
    node_addr: NodeAddr
    ticket: str | None = None


class Status(_Frame):
    """The result of ``status`` (transport spec 2.6).

    Arguments:
        bound: Whether the iroh endpoint is bound.
        trusted_peers: Number of trusted, non-revoked peers.
        active_tunnels: Number of currently active tunnels.
    """

    bound: bool
    trusted_peers: int = 0
    active_tunnels: int = 0


class TrustPeer(_Frame):
    """One entry in the trust store (transport spec 5.1).

    Arguments:
        node_id: The peer's NodeId, lowercase hex.
        label: Human label set at pairing time.
        role: The peer's role at pairing time (``dialer`` or ``listener``).
        added_at: Unix seconds when the peer was added.
        added_via: The pairing method tag, for example ``pair-sas-v1``.
        revoked: Whether the peer has been revoked.
        revoked_at: Unix seconds when revoked, or None.
    """

    node_id: str
    label: str = ""
    role: str = ""
    added_at: int | None = None
    added_via: str = ""
    revoked: bool = False
    revoked_at: int | None = None


class RevokeResult(_Frame):
    """The result of ``trust.revoke`` (transport spec 8.4).

    Arguments:
        revoked_node_id: The NodeId that was revoked.
        torn_down: How many live connections from that peer were dropped.
    """

    revoked_node_id: str
    torn_down: int = 0


class TunnelInfo(_Frame):
    """The result of a successful ``tunnel.open`` (transport spec 8.3).

    Arguments:
        direct: True when the path is hole-punched direct, False when relayed.
        relay_url: The relay URL in use, if the path rides the relay.
    """

    direct: bool = False
    relay_url: str | None = None


class ControlAttachInfo(_Frame):
    """The result of a successful ``control.attach`` (tools.md section 3.1).

    The listener sidecar surfaces the next accepted tool-control stream and hands
    back the verified peer identity out of band, once, binding the whole stream to
    that one peer (there is no per-frame side channel over the raw passthrough).

    Arguments:
        node_id: The verified iroh peer NodeId on the far end, lowercase hex. This
            is the authorization identity for every frame on the stream.
        direct: True when the path is hole-punched direct, False when relayed.
        alpn: The plane the stream belongs to, echoed by the sidecar. Absent from
            a sidecar that predates the sync ALPN, which only serves tool control.
    """

    node_id: str
    direct: bool = False
    alpn: str | None = None


class SidecarEvent(BaseModel):
    """An unsolicited server-to-client event (transport spec 2.3, 2.6).

    Events are intentionally untyped in their ``data`` payload: the set of event
    kinds grows over time and their shapes vary, so callers match on
    :attr:`name` and read the fields they need.

    Arguments:
        name: The event name, for example ``peer.connected`` or ``tunnel.accepted``.
        data: The event payload as delivered on the wire.
    """

    model_config = ConfigDict(extra="ignore")

    name: str
    data: dict[str, Any] = Field(default_factory=dict)
