// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import com.doyledit.sotto.chat.RestHttpException
import com.doyledit.sotto.chat.TunnelingChatCompletionsClient
import com.doyledit.sotto.chat.UnpairedChatCompletionsClient
import com.doyledit.sotto.projects.MacNotPairedException
import com.doyledit.sotto.sync.SyncStreamException
import com.doyledit.sotto.tools.control.ControlStreamException
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Test
import java.io.EOFException
import java.net.ConnectException

/** Failures map to a fixed class by type; no message ever reaches the log (issue #464, Task 2). */
class LinkFailureMapperTest {
    @Test
    fun aTimeoutMapsToTimeout() =
        runTest {
            val error = runCatching { withTimeout(1) { kotlinx.coroutines.awaitCancellation() } }.exceptionOrNull()!!
            assertEquals(LinkFailure.TIMEOUT to null, LinkFailureMapper.map(error))
            assertEquals(true, error is TimeoutCancellationException)
        }

    @Test
    fun anHttpRefusalMapsToHttpStatusWithItsCode() {
        val error = RestHttpException(503, "orchestrator_locked", null, null)
        assertEquals(LinkFailure.HTTP_STATUS to 503, LinkFailureMapper.map(error))
    }

    @Test
    fun anUnpairedPhoneMapsToNotPaired() {
        assertEquals(LinkFailure.NOT_PAIRED to null, LinkFailureMapper.map(MacNotPairedException()))
    }

    @Test
    fun aRefusedConnectionAndADeadSidecarAreTheirOwnClasses() {
        assertEquals(LinkFailure.REFUSED to null, LinkFailureMapper.map(ConnectException("nope")))
        assertEquals(LinkFailure.SIDECAR_DOWN to null, LinkFailureMapper.map(ControlStreamException("x")))
    }

    @Test
    fun aDroppedStreamMapsToDropped() {
        assertEquals(LinkFailure.DROPPED to null, LinkFailureMapper.map(EOFException("gone")))
    }

    @Test
    fun anUnknownErrorMapsToOther() {
        assertEquals(LinkFailure.OTHER to null, LinkFailureMapper.map(IllegalArgumentException("who knows")))
    }

    @Test
    fun theProducedEventNeverContainsTheExceptionMessage() {
        val secret = "https://mac.example/node-abcdef Alice +15551234567"
        val log = RecordingDiagnosticsLog()
        val collapser = LinkEventCollapser(log, LinkPlane.DATA, FakeDeviceContext, clock = { 1L })

        collapser.failure(IllegalStateException(secret))
        collapser.failure(RestHttpException(500, secret, secret, secret, secret))
        collapser.flush()

        assertEquals(2, log.events.size)
        log.events.forEach { assertFalse(it.toString().contains("Alice")) }
        log.events.forEach { assertFalse(it.toString().contains("mac.example")) }
        log.events.forEach { assertFalse(it.toString().contains("5551234567")) }
    }

    @Test
    fun aSidecarReportedDialFailureKeepsItsMeaning() {
        fun control(code: String?) = LinkFailureMapper.map(ControlStreamException("ignored text", code)).first

        fun sync(code: String?) = LinkFailureMapper.map(SyncStreamException("ignored text", code)).first

        assertEquals(LinkFailure.NOT_PAIRED, control("not_paired"))
        assertEquals(LinkFailure.NOT_PAIRED, sync("peer_revoked"))
        assertEquals(LinkFailure.TIMEOUT, control("dial_timeout"))
        assertEquals(LinkFailure.TIMEOUT, sync("dial_timeout"))
        assertEquals(LinkFailure.REFUSED, control("dial_failed"))
        assertEquals(LinkFailure.DROPPED, sync("tunnel_closed"))
        assertEquals(LinkFailure.SIDECAR_DOWN, control("internal"))
        assertEquals(LinkFailure.SIDECAR_DOWN, sync(null))
        assertEquals(LinkFailure.OTHER, control("some_future_code"))
    }

    @Test
    fun theSidecarCodeMapperNeverEchoesTheCode() {
        val log = RecordingDiagnosticsLog()
        val collapser = LinkEventCollapser(log, LinkPlane.CONTROL, FakeDeviceContext, clock = { 1L })
        collapser.failure(ControlStreamException("Alice +15551234567", "weird_code_with_name"))
        collapser.flush()
        assertFalse(log.events.single().toString().contains("weird_code"))
        assertFalse(log.events.single().toString().contains("Alice"))
    }

    @Test
    fun aTurnFailureCodeMapsToAFixedClass() {
        val unreachable = TunnelingChatCompletionsClient.MAC_UNREACHABLE
        val macError = TunnelingChatCompletionsClient.MAC_HTTP_ERROR
        val locked = TunnelingChatCompletionsClient.ORCHESTRATOR_LOCKED
        assertEquals(LinkFailure.DROPPED, LinkFailureMapper.fromTurnFailure(unreachable))
        assertEquals(LinkFailure.DROPPED, LinkFailureMapper.fromTurnFailure(null))
        val unpaired = UnpairedChatCompletionsClient.NOT_PAIRED
        assertEquals(LinkFailure.NOT_PAIRED, LinkFailureMapper.fromTurnFailure(unpaired))
        assertEquals(LinkFailure.HTTP_STATUS, LinkFailureMapper.fromTurnFailure(macError))
        assertEquals(LinkFailure.HTTP_STATUS, LinkFailureMapper.fromTurnFailure(locked))
        assertEquals(LinkFailure.OTHER, LinkFailureMapper.fromTurnFailure("some_unknown_code 10.0.0.5"))
    }
}
