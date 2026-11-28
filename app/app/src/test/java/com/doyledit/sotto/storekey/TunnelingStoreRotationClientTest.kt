// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import com.doyledit.sotto.transport.DuplexStream
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.InputStream
import java.util.concurrent.CountDownLatch

private const val ROT_MAC = "5660d5c84571639dddf3f692262f183f0842ab0c36f246bf1deaecec7d8bf7de"
private const val ROT_HELLO =
    """{"id":"1","ok":true,"result":{"protocol_version":1,"role":"dial",""" +
        """"node_id":"$ROT_MAC","sidecar_version":"0.1.0","tcp_port":0}}"""
private const val ROT_TUNNEL = """{"id":"2","ok":true,"result":{"direct":true,"relay_url":null}}"""

class TunnelingStoreRotationClientTest {
    private class FakeConnector(private val serverBytes: ByteArray) : SidecarConnector {
        val sent = ByteArrayOutputStream()

        override suspend fun open() = DuplexStream(ByteArrayInputStream(serverBytes), sent)
    }

    private fun envelope(
        code: String,
        message: String = "m",
    ) = """{"error":{"message":"$message","type":"t","param":null,"code":"$code"}}"""

    private fun http(
        status: String,
        body: String,
    ) = buildString {
        append("HTTP/1.1 $status\r\n")
        append("Content-Length: ${body.toByteArray().size}\r\n")
        append("Connection: close\r\n\r\n")
        append(body)
    }

    private fun client(
        response: String,
        timeoutMs: Long = 5_000,
    ): Pair<TunnelingStoreRotationClient, FakeConnector> {
        val connector = FakeConnector(("$ROT_HELLO\n$ROT_TUNNEL\n$response").toByteArray())
        return TunnelingStoreRotationClient(connector, readTimeoutMs = timeoutMs) { MacPeer(ROT_MAC) } to connector
    }

    private fun rotate(response: String) = runBlocking { client(response).first.rotate("T0xE", "TkVX") }

    private fun probe(response: String) = runBlocking { client(response).first.probe("TkVX") }

    private fun confirm(response: String) = runBlocking { client(response).first.confirm("TkVX") }

    @Test
    fun rotatePostsBothKeysToTheRotateRoute() =
        runBlocking {
            val (c, connector) = client(http("200 OK", """{"status":"rotated"}"""))
            assertEquals(RotateResult.Rotated, c.rotate("T0xE", "TkVX"))
            val sent = connector.sent.toByteArray().decodeToString()
            assertTrue(sent.contains("POST /v1/rotate-key "))
            assertTrue(sent.contains("\"old_key\":\"T0xE\"") && sent.contains("\"new_key\":\"TkVX\""))
        }

    @Test
    fun rotateMapsEveryAnswerTheMacGives() {
        assertEquals(RotateResult.InvalidKey, rotate(http("400 Bad Request", envelope("invalid_key"))))
        assertEquals(
            RotateResult.EncryptionDisabled,
            rotate(http("409 Conflict", envelope("encryption_disabled"))),
        )
        assertEquals(RotateResult.KeyMismatch, rotate(http("409 Conflict", envelope("key_mismatch"))))
        assertEquals(
            RotateResult.RotationInProgress,
            rotate(http("409 Conflict", envelope("rotation_in_progress"))),
        )
        assertEquals(RotateResult.Locked, rotate(http("503 Service Unavailable", envelope("orchestrator_locked"))))
        assertEquals(RotateResult.BusyRetry, rotate(http("503 Service Unavailable", envelope("busy_retry"))))
    }

    @Test
    fun aRotationFailureCarriesTheMacsMessageForTheOwner() {
        val msg = "the key rotation failed and was rolled back (messages.content: 3 rows); the old key still works"
        val result = rotate(http("500 Internal Server Error", envelope("rotation_failed", msg)))
        assertEquals(RotateResult.Failed(msg), result)
    }

    // The Mac can answer an error after it committed (a failure in its post-commit steps, a proxy in
    // between), so only the pairs the contract calls "nothing changed" may discard the new key.
    @Test
    fun anyAnswerTheContractDoesNotCallNothingChangedIsUnknown() {
        val unknown = RotateResult.Unknown
        assertEquals(unknown, rotate(http("409 Conflict", envelope("something_else"))))
        assertEquals(unknown, rotate(http("409 Conflict", "not json")))
        assertEquals(unknown, rotate(http("502 Bad Gateway", "")))
        assertEquals(unknown, rotate(http("500 Internal Server Error", envelope("internal_error"))))
        assertEquals(unknown, rotate(http("500 Internal Server Error", "")))
        assertEquals(unknown, rotate(http("503 Service Unavailable", envelope("rotation_in_progress"))))
        assertEquals(unknown, rotate(http("404 Not Found", envelope("key_mismatch"))))
        assertEquals(unknown, rotate(http("500 Internal Server Error", envelope("key_mismatch"))))
    }

    @Test
    fun aTruncatedErrorBodyIsUnknown() {
        val cut = """{"error":{"message":"rolled back","type":"server_error","para"""
        val raw = "HTTP/1.1 500 Internal Server Error\r\nContent-Length: 400\r\n\r\n$cut"
        assertEquals(RotateResult.Unknown, rotate(raw))
    }

    @Test
    fun aSuccessWithoutTheDocumentedBodyIsUnknownNotRotated() {
        assertEquals(RotateResult.Unknown, rotate(http("200 OK", "")))
        assertEquals(RotateResult.Unknown, rotate(http("200 OK", """{"status":"confirmed"}""")))
        assertEquals(RotateResult.Unknown, rotate(http("200 OK", "<html>proxy</html>")))
        assertEquals(RotateResult.Unknown, rotate(http("204 No Content", "")))
    }

    @Test
    fun aReplyThatEndsBeforeAStatusLineIsUnknownBecauseTheMacMayHaveCommitted() {
        assertEquals(RotateResult.Unknown, rotate(""))
    }

    @Test
    fun aSidecarThatCannotBeOpenedIsNotSentSoTheKeyIsSafeToDiscard() {
        val down = SidecarConnector { throw java.io.IOException("down") }
        val c = TunnelingStoreRotationClient(down) { MacPeer(ROT_MAC) }
        assertEquals(RotateResult.NotSent, runBlocking { c.rotate("a", "b") })
    }

    @Test
    fun anUnpairedPhoneIsNotSent() {
        val c = TunnelingStoreRotationClient(FakeConnector(ByteArray(0))) { null }
        assertEquals(RotateResult.NotSent, runBlocking { c.rotate("a", "b") })
        assertEquals(ConfirmResult.Failed, runBlocking { c.confirm("b") })
    }

    @Test
    fun theBodyReadIsBoundedByTheDeclaredLengthAndTheCap() {
        val huge = "x".repeat(100_000)
        val raw = "HTTP/1.1 500 Internal Server Error\r\nContent-Length: 100000\r\n\r\n$huge"
        assertEquals("an unparseable capped body is no proof the Mac rolled back", RotateResult.Unknown, rotate(raw))
    }

    @Test
    fun aReplyThatNeverArrivesIsUnknownAfterTheReadTimeout() {
        val release = CountDownLatch(1)
        val hung =
            object : InputStream() {
                private val head = ("$ROT_HELLO\n$ROT_TUNNEL\n").toByteArray()
                private var i = 0

                override fun read(): Int {
                    if (i < head.size) return head[i++].toInt()
                    release.await()
                    return -1
                }
            }
        val connector = SidecarConnector { DuplexStream(hung, ByteArrayOutputStream()) { release.countDown() } }
        val c = TunnelingStoreRotationClient(connector, readTimeoutMs = 150) { MacPeer(ROT_MAC) }
        assertEquals(RotateResult.Unknown, runBlocking { c.rotate("a", "b") })
    }

    // A blocking read does not answer to cancellation, and the watchdog is a child of the cancelled
    // scope, so without its own close the socket (and the delivery lock behind it) would stay held.
    @Test
    fun cancellingTheCallerClosesTheConnectionSoAHungReadCannotHoldTheLock() {
        val release = CountDownLatch(1)
        val closed = CountDownLatch(1)
        val reading = CountDownLatch(1)
        val hung =
            object : InputStream() {
                private val head = ("$ROT_HELLO\n$ROT_TUNNEL\n").toByteArray()
                private var i = 0

                override fun read(): Int {
                    if (i < head.size) return head[i++].toInt()
                    reading.countDown()
                    release.await()
                    return -1
                }
            }
        val connector =
            SidecarConnector {
                DuplexStream(hung, ByteArrayOutputStream()) {
                    closed.countDown()
                    release.countDown()
                }
            }
        val c = TunnelingStoreRotationClient(connector, readTimeoutMs = 60_000) { MacPeer(ROT_MAC) }
        // Its own scope, so a mutant that leaves the read hung fails here instead of hanging the run.
        val scope = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.Dispatchers.Default)
        val call = scope.launch { c.rotate("a", "b") }
        assertTrue(reading.await(5, java.util.concurrent.TimeUnit.SECONDS))
        call.cancel()
        val wasClosed = closed.await(5, java.util.concurrent.TimeUnit.SECONDS)
        release.countDown()
        assertTrue("the connection is closed on cancel", wasClosed)
    }

    @Test
    fun cancellationIsRethrown() {
        val c = TunnelingStoreRotationClient({ throw CancellationException("stop") }) { MacPeer(ROT_MAC) }
        assertThrows(CancellationException::class.java) { runBlocking { c.rotate("a", "b") } }
        assertThrows(CancellationException::class.java) { runBlocking { c.confirm("b") } }
    }

    @Test
    fun confirmPostsTheKeyAndMapsEveryAnswer() {
        val (c, connector) = client(http("200 OK", """{"status":"confirmed"}"""))
        assertEquals(ConfirmResult.Confirmed, runBlocking { c.confirm("TkVX") })
        val sent = connector.sent.toByteArray().decodeToString()
        assertTrue(sent.contains("POST /v1/rotate-key/confirm ") && sent.contains("\"key\":\"TkVX\""))

        assertEquals(ConfirmResult.KeyMismatch, confirm(http("409 Conflict", envelope("key_mismatch"))))
        assertEquals(
            ConfirmResult.RotationInProgress,
            confirm(http("409 Conflict", envelope("rotation_in_progress"))),
        )
        assertEquals(ConfirmResult.Locked, confirm(http("503 Service Unavailable", envelope("orchestrator_locked"))))
        assertEquals(
            ConfirmResult.CopyNotDeleted,
            confirm(http("500 Internal Server Error", envelope("copy_not_deleted"))),
        )
        assertEquals(ConfirmResult.InvalidKey, confirm(http("400 Bad Request", envelope("invalid_key"))))
        assertEquals(ConfirmResult.Rejected, confirm(http("409 Conflict", envelope("other"))))
        assertEquals(ConfirmResult.Failed, confirm(http("500 Internal Server Error", envelope("other"))))
        assertEquals(ConfirmResult.Failed, confirm(http("502 Bad Gateway", "")))
        assertEquals(ConfirmResult.Failed, confirm(""))
    }

    @Test
    fun probePostsTheProbeFlagAndOnlyAVerifiedBodyIsVerified() {
        val (c, connector) = client(http("200 OK", """{"status":"verified"}"""))
        assertEquals(ProbeResult.Verified, runBlocking { c.probe("TkVX") })
        val sent = connector.sent.toByteArray().decodeToString()
        assertTrue(sent.contains("POST /v1/rotate-key/confirm "))
        assertTrue(sent.contains("\"key\":\"TkVX\"") && sent.contains("\"probe\":true"))

        assertEquals(ProbeResult.KeyMismatch, probe(http("409 Conflict", envelope("key_mismatch"))))
        // A Mac that ignores the flag answers "confirmed" (and has deleted its copy): not verified.
        assertEquals(ProbeResult.Unknown, probe(http("200 OK", """{"status":"confirmed"}""")))
        assertEquals(ProbeResult.Unknown, probe(http("204 No Content", "")))
        assertEquals(ProbeResult.Unknown, probe(http("200 OK", "not json")))
        assertEquals(ProbeResult.Unknown, probe(http("409 Conflict", envelope("rotation_in_progress"))))
        assertEquals(ProbeResult.Unknown, probe(http("503 Service Unavailable", envelope("orchestrator_locked"))))
        assertEquals(ProbeResult.Unknown, probe(http("500 Internal Server Error", envelope("other"))))
        assertEquals(ProbeResult.Unknown, probe(""))
    }
}
