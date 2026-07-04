// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [ApiClient], the dial-mode bring-up that turns the sidecar `hello`
 * response and the local trust store into a usable [SidecarConnection]
 * (docs/specs/transport.md sections 2.2, 2.5, and 8.3). They pin the corrected data-plane
 * contract: bring-up resolves the dialed NodeId and control port without hardcoding any
 * address, and, crucially, does not eagerly open (and orphan) a single tunnel. Each data
 * connection opens its own `tunnel.open` through [SidecarConnection.openDataChannel],
 * because the loopback listener is an NDJSON control channel that must be upgraded
 * per-connection, not a reusable HTTP base URL.
 */
class ApiClientTest {
    private val macNodeId = "d75a3f0e2764843cf230ae041398e141bab711e4cd79d139ae44fc584a6bf4e0"

    /** Records what [ApiClient] asks of the sidecar so the test can assert on it. */
    private class RecordingSidecarControl(
        private val hello: SidecarHello,
    ) : SidecarControl {
        val tunnelRequests = mutableListOf<TunnelRequest>()

        override suspend fun hello(): SidecarHello = hello

        override suspend fun openTunnel(request: TunnelRequest): TunnelOpened {
            tunnelRequests += request
            return TunnelOpened(direct = false, relayUrl = null)
        }
    }

    @Test
    fun connectResolvesTheDialedNodeAndControlPortWithoutOrphaningATunnel() =
        runTest {
            val control = RecordingSidecarControl(dialHello(tcpPort = 45123))
            val client = ApiClient(control, TrustStore { macNodeId })

            val connection = client.connect()

            assertEquals(macNodeId, connection.dialedNodeId)
            assertEquals(45123, connection.controlPort)
            assertEquals(
                "connect must not open (and orphan) a tunnel; each data connection opens its own",
                0,
                control.tunnelRequests.size,
            )
        }

    @Test
    fun openDataChannelOpensAFreshTunnelPerConnectionOnTheDataAlpn() =
        runTest {
            val control = RecordingSidecarControl(dialHello(tcpPort = 45123))
            val client = ApiClient(control, TrustStore { macNodeId })

            val connection = client.connect()
            connection.openDataChannel()
            connection.openDataChannel()

            assertEquals("one tunnel.open per data connection", 2, control.tunnelRequests.size)
            control.tunnelRequests.forEach { request ->
                assertEquals(macNodeId, request.nodeId)
                assertEquals(TunnelRequest.DATA_ALPN, request.alpn)
                assertEquals("sotto/data/1", request.alpn)
            }
        }

    @Test
    fun connectCarriesThePerLaunchLocalAuthToken() =
        runTest {
            val control = RecordingSidecarControl(dialHello(tcpPort = 45123, authToken = "local-secret"))
            val client = ApiClient(control, TrustStore { macNodeId })

            val connection = client.connect()

            assertEquals("local-secret", connection.localAuthToken)
        }

    @Test
    fun connectLeavesTheAuthTokenNullWhenTheSidecarAdvertisesNone() =
        runTest {
            val control = RecordingSidecarControl(dialHello(tcpPort = 45123))
            val client = ApiClient(control, TrustStore { macNodeId })

            val connection = client.connect()

            assertNull(connection.localAuthToken)
        }

    @Test
    fun connectFailsWhenNoMacIsTrustedYet() =
        runTest {
            val control = RecordingSidecarControl(dialHello(tcpPort = 45123))
            val client = ApiClient(control, TrustStore { null })

            val error = runCatching { client.connect() }.exceptionOrNull()

            assertTrue("expected NotPairedException but was $error", error is NotPairedException)
            assertEquals("no tunnel is opened without a trusted peer", 0, control.tunnelRequests.size)
        }

    @Test
    fun connectFailsWhenTheSidecarReportsNoLoopbackPort() =
        runTest {
            val control = RecordingSidecarControl(dialHello(tcpPort = 0))
            val client = ApiClient(control, TrustStore { macNodeId })

            val error = runCatching { client.connect() }.exceptionOrNull()

            assertTrue(
                "expected SidecarUnavailableException but was $error",
                error is SidecarUnavailableException,
            )
            assertEquals("no tunnel is opened without a loopback port", 0, control.tunnelRequests.size)
        }

    private fun dialHello(
        tcpPort: Int,
        authToken: String? = null,
    ): SidecarHello =
        SidecarHello(
            protocolVersion = 1,
            role = "dial",
            nodeId = "a91c00000000000000000000000000000000000000000000000000000000007f",
            sidecarVersion = "0.1.0",
            tcpPort = tcpPort,
            authToken = authToken,
        )
}
