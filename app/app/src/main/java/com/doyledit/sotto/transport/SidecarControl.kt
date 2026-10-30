// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

/**
 * The dial-mode control surface of the local iroh sidecar (docs/specs/transport.md
 * section 2). It is the narrow set of control-channel calls [ApiClient] needs to bring
 * the data plane up: greet the sidecar to learn its loopback port, then open a tunnel to
 * the trusted Mac.
 *
 * Callers depend only on this interface, not on the NDJSON socket wire. The real
 * implementation speaks the control protocol over the app's private loopback socket
 * (section 2.2); tests supply a fake that records the requests and returns canned
 * results, so the bring-up logic is exercised without a live sidecar.
 *
 * Each method owns its own socket connection. Control RPC and data never interleave on
 * one connection (section 2.2): [openTunnel] consumes its connection into raw passthrough
 * on success, so it must not share the connection [hello] uses for control calls.
 */
interface SidecarControl {
    /**
     * Greets the sidecar, negotiating the protocol version and learning its identity and
     * loopback data port (docs/specs/transport.md section 2.5). This is the first control
     * request on a connection.
     *
     * @return the sidecar's [SidecarHello], whose `tcpPort` names the loopback port future
     *     data connections use.
     */
    suspend fun hello(): SidecarHello

    /**
     * Opens a QUIC data tunnel to a trusted peer (docs/specs/transport.md sections 2.6
     * and 8.3). On success the underlying socket connection flips to raw passthrough for
     * the carried HTTP/SSE traffic.
     *
     * @param request the peer NodeId to dial and the data-plane ALPN to present.
     * @return the [TunnelOpened] result describing whether the path is direct or relayed.
     */
    suspend fun openTunnel(request: TunnelRequest): TunnelOpened
}

/**
 * The `hello` response (docs/specs/transport.md section 2.5). Field names match the wire
 * JSON; unknown fields are ignored by the decoder. `tcpPort` is non-zero only for the
 * Android in-process loopback sidecar and names the loopback control port the app opens
 * data channels against. `authToken`, when present, is the per-launch local
 * authorization token higher-level clients must present on every data-plane request so a
 * co-resident app cannot ride the loopback tunnel (see [SidecarConnection.localAuthToken]).
 */
@Serializable
data class SidecarHello(
    @SerialName("protocol_version") val protocolVersion: Int = 1,
    val role: String = "",
    @SerialName("node_id") val nodeId: String = "",
    @SerialName("sidecar_version") val sidecarVersion: String = "",
    @SerialName("tcp_port") val tcpPort: Int = 0,
    @SerialName("auth_token") val authToken: String? = null,
)

/**
 * The `tunnel.open` params (docs/specs/transport.md sections 2.6 and 8.3): the trusted
 * peer NodeId to dial and the data-plane ALPN, which defaults to [DATA_ALPN].
 */
@Serializable
data class TunnelRequest(
    @SerialName("node_id") val nodeId: String,
    val alpn: String = DATA_ALPN,
) {
    companion object {
        /**
         * The data-plane ALPN both peers present when tunneling orchestrator traffic
         * (docs/specs/transport.md section 10). The pairing ALPN is separate and owned by
         * the pairing flow.
         */
        const val DATA_ALPN: String = "sotto/data/1"
    }
}

/**
 * The `tunnel.open` result (docs/specs/transport.md section 8.3). `direct` is true when the
 * connection is proven to carry its data over a direct path and false when a direct path could
 * not be proven, which includes riding the relay but is not limited to it (section 2.6);
 * `relayUrl` names the relay in use, or is `null` on a direct path.
 */
@Serializable
data class TunnelOpened(
    val direct: Boolean = false,
    @SerialName("relay_url") val relayUrl: String? = null,
)
