// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

/**
 * Brings the dial-mode data plane up (docs/specs/transport.md sections 2.2, 2.5, and
 * 8.3). It removes all manual address entry: the sidecar is greeted to learn its own
 * loopback control listener, and the dialed NodeId is read from the local trust store.
 *
 * Bring-up does not open a tunnel. Per transport.md 2.2 the loopback listener is an
 * NDJSON control channel and every data connection must send its own `tunnel.open`
 * before the socket flips to raw HTTP/SSE passthrough. So [connect] only resolves the
 * connection handle; each data connection is opened, one tunnel at a time, through
 * [SidecarConnection.openDataChannel]. Modelling the data plane as a single reusable
 * `http://127.0.0.1:<port>` base URL is wrong: writing HTTP straight at the control
 * port lands on a fresh control socket that is waiting for NDJSON, not raw HTTP.
 *
 * @property control the sidecar control surface used to greet and open tunnels.
 * @property trustStore the source of the trusted Mac NodeId to dial.
 */
class ApiClient(
    private val control: SidecarControl,
    private val trustStore: TrustStore,
) {
    /**
     * Greets the sidecar and resolves the [SidecarConnection] the app opens data
     * channels through. No tunnel is opened here (see the class doc): opening a tunnel
     * per data connection is the caller's job via [SidecarConnection.openDataChannel].
     *
     * @return the resolved [SidecarConnection], carrying the dialed NodeId, the loopback
     *     control port, and the per-launch local authorization token.
     * @throws NotPairedException when no live trusted Mac is in the trust store.
     * @throws SidecarUnavailableException when the sidecar reports no loopback control
     *     port (`tcp_port <= 0`), so there is no listener to open data channels against.
     */
    suspend fun connect(): SidecarConnection {
        val nodeId = trustStore.dialedNodeId() ?: throw NotPairedException()
        val hello = control.hello()
        if (hello.tcpPort <= 0) throw SidecarUnavailableException(hello.tcpPort)
        return SidecarConnection(
            dialedNodeId = nodeId,
            controlPort = hello.tcpPort,
            localAuthToken = hello.authToken,
            control = control,
        )
    }
}

/**
 * A live dial-mode connection handle to the trusted Mac.
 *
 * This is not a reusable HTTP base URL. Per docs/specs/transport.md 2.2/8.3 a data
 * connection begins as a control connection and must send `tunnel.open` before HTTP
 * bytes flow, and control RPC and data never interleave on one connection, so a fresh
 * tunnel is opened for every data connection through [openDataChannel].
 *
 * [localAuthToken] is the per-launch authorization token the sidecar reported in its
 * `hello`. The embedded Android sidecar's data plane is a loopback TCP port any
 * co-resident app can reach, so it is not a trust boundary on its own (unlike the
 * `0600` Unix socket on the Mac, transport.md 2.2); higher-level clients must present
 * this token on every request and the sidecar must reject connections that omit it. The
 * enforcing check lives in the Phase 0 Rust sidecar; this field is the app-side carrier.
 *
 * @property dialedNodeId the trusted Mac the tunnels are opened to.
 * @property controlPort the sidecar's loopback control port, for diagnostics only.
 * @property localAuthToken the per-launch local authorization token, or `null` when the
 *     sidecar advertised none.
 */
class SidecarConnection(
    val dialedNodeId: String,
    val controlPort: Int,
    val localAuthToken: String?,
    private val control: SidecarControl,
) {
    /**
     * Opens one data channel to the dialed Mac, sending a fresh `tunnel.open` whose
     * socket flips to raw passthrough on `ok` (docs/specs/transport.md 8.3). Call this
     * once per HTTP connection; the opened passthrough socket is owned by [control] and
     * carries the HTTP/1.1 + SSE traffic for that one connection only.
     *
     * @return the [TunnelOpened] result describing whether the path is direct or relayed.
     */
    suspend fun openDataChannel(): TunnelOpened = control.openTunnel(TunnelRequest(nodeId = dialedNodeId))
}

/**
 * Raised by [ApiClient.connect] when no live trusted Mac is present, so the app has
 * nothing to dial and must send the user through pairing first.
 */
class NotPairedException : Exception("no trusted Mac in the local trust store")

/**
 * Raised by [ApiClient.connect] when the sidecar `hello` reports no loopback control
 * port (`tcp_port <= 0`). Only the embedded dial-mode sidecar advertises this port
 * (docs/specs/transport.md section 2.5), so its absence means the sidecar is not in a
 * state the app can dial through.
 *
 * @property tcpPort the unusable port the sidecar reported, for diagnostics.
 */
class SidecarUnavailableException(
    val tcpPort: Int,
) : Exception("sidecar reported no loopback control port (tcp_port=$tcpPort)")
