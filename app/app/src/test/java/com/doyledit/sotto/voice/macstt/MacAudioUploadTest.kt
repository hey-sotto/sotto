// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import com.doyledit.sotto.diagnostics.DiagnosticsEvent
import com.doyledit.sotto.diagnostics.DurationBucket
import com.doyledit.sotto.diagnostics.MacUploadEvent
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.currentTime
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException

private const val OK_BODY = """{"task":"transcribe","duration":1.5,"text":"hello world","segments":[]}"""

private class FakeStream(
    private val transport: FakeTransport,
) : UploadStream {
    var finished = false
    var aborted = false

    override suspend fun write(chunk: ByteArray) {
        transport.writeAttempts++
        if (transport.failWritesFrom != null && transport.writeAttempts >= transport.failWritesFrom!!) {
            throw IOException("link dropped")
        }
        transport.written += chunk
    }

    override suspend fun finish(): UploadReply {
        finished = true
        delay(transport.finishDelayMs)
        return transport.reply
    }

    override fun abort() {
        aborted = true
    }
}

private class FakeTransport(
    var openDelayMs: Long = 0,
    var openError: Exception? = null,
    var reply: UploadReply = UploadReply(200, OK_BODY),
    var finishDelayMs: Long = 0,
    var failWritesFrom: Int? = null,
    override var lastSetupMillis: Long? = 20,
) : UploadTransport {
    var opens = 0
    var openCompleted = false
    var contentType: String? = null
    var writeAttempts = 0
    val written = mutableListOf<ByteArray>()
    val streams = mutableListOf<FakeStream>()

    override suspend fun open(contentType: String): UploadStream {
        opens++
        this.contentType = contentType
        delay(openDelayMs)
        openError?.let { throw it }
        openCompleted = true
        return FakeStream(this).also { streams += it }
    }
}

@OptIn(ExperimentalCoroutinesApi::class)
class MacAudioUploadTest {
    private fun TestScope.uploader(
        transport: FakeTransport,
        log: MutableList<MacUploadEvent> = mutableListOf(),
    ) = MacAudioUploader(
        transport = transport,
        scope = this,
        clock = { currentTime },
        log = { log += it },
        wallClock = { 1_000L + currentTime },
    )

    private fun chunk(n: Int) = byteArrayOf(n.toByte())

    @Test
    fun anOpenStreamCarriesTheChunksAndReturnsTheTextAndDuration() =
        runTest {
            val transport = FakeTransport()
            val upload = uploader(transport).begin(OggOpusUploadEncoder.CONTENT_TYPE, UploadCaptureKind.DICTATION)!!
            runCurrent()
            assertTrue(upload.offer(chunk(1), 100))
            assertTrue(upload.offer(chunk(2), 100))
            runCurrent()
            val result = upload.close()
            assertEquals(UploadResult.Ok("hello world", 1.5), result)
            assertEquals(listOf(1, 2), transport.written.map { it[0].toInt() })
            assertEquals("audio/ogg; codecs=opus", transport.contentType)
        }

    @Test
    fun aBlankTextIsEmpty() =
        runTest {
            val transport = FakeTransport(reply = UploadReply(200, """{"text":"  ","duration":0.4}"""))
            val upload = uploader(transport).begin("x", UploadCaptureKind.DICTATION)!!
            assertEquals(UploadResult.Empty, upload.close())
        }

    @Test
    fun aMissingDurationDefaultsToZero() =
        runTest {
            val transport = FakeTransport(reply = UploadReply(200, """{"text":"hi"}"""))
            val upload = uploader(transport).begin("x", UploadCaptureKind.DICTATION)!!
            assertEquals(UploadResult.Ok("hi", 0.0), upload.close())
        }

    @Test
    fun aStreamThatOpensAt900msStillGetsEveryQueuedChunkInOrder() =
        runTest {
            val transport = FakeTransport(openDelayMs = 900)
            val upload = uploader(transport).begin("x", UploadCaptureKind.DICTATION)!!
            upload.offer(chunk(1), 100)
            advanceTimeBy(300)
            upload.offer(chunk(2), 100)
            advanceTimeBy(300)
            upload.offer(chunk(3), 100)
            assertEquals(UploadState.OPENING, upload.state.value)
            advanceTimeBy(301)
            runCurrent()
            assertEquals(UploadState.OPEN, upload.state.value)
            val result = upload.close()
            assertTrue(result is UploadResult.Ok)
            assertEquals(listOf(1, 2, 3), transport.written.map { it[0].toInt() })
        }

    @Test
    fun aStreamThatOpensAt1100msIsDroppedAtOneSecondAndNeverUsed() =
        runTest {
            val transport = FakeTransport(openDelayMs = 1100)
            val upload = uploader(transport).begin("x", UploadCaptureKind.DICTATION)!!
            upload.offer(chunk(1), 100)
            advanceTimeBy(999)
            assertEquals(UploadState.OPENING, upload.state.value)
            advanceTimeBy(2)
            runCurrent()
            assertEquals(UploadState.OPEN_TIMEOUT, upload.state.value)
            assertEquals(UploadResult.Failed(UploadFailure.OPEN_TIMEOUT), upload.close())
            advanceTimeBy(500)
            assertFalse("the late stream must not open", transport.openCompleted)
            assertEquals(emptyList<ByteArray>(), transport.written)
            assertFalse(upload.offer(chunk(2), 100))
        }

    @Test
    fun anOpenErrorFailsTheCaptureWithoutRetry() =
        runTest {
            val transport = FakeTransport(openError = IOException("no tunnel"))
            val upload = uploader(transport).begin("x", UploadCaptureKind.DICTATION)!!
            assertEquals(UploadResult.Failed(UploadFailure.LINK_ERROR), upload.close())
            assertEquals(1, transport.opens)
        }

    @Test
    fun aMidBodyErrorFailsTheCaptureWithoutRetry() =
        runTest {
            val transport = FakeTransport(failWritesFrom = 3, reply = UploadReply(200, OK_BODY))
            transport.reply = UploadReply(-1, "")
            val upload = uploader(transport).begin("x", UploadCaptureKind.DICTATION)!!
            runCurrent()
            repeat(5) { upload.offer(chunk(it), 100) }
            runCurrent()
            assertEquals(UploadState.FAILED, upload.state.value)
            assertFalse(upload.offer(chunk(9), 100))
            assertEquals(UploadResult.Failed(UploadFailure.LINK_ERROR), upload.close())
            assertEquals(1, transport.opens)
            assertEquals(3, transport.writeAttempts)
            assertTrue(transport.streams[0].aborted)
        }

    @Test
    fun aWriteErrorFollowedByAnEarly503IsStillARefusal() =
        runTest {
            val transport = FakeTransport(failWritesFrom = 1, reply = UploadReply(503, ""))
            val up = uploader(transport)
            val upload = up.begin("x", UploadCaptureKind.DICTATION)!!
            runCurrent()
            upload.offer(chunk(1), 100)
            runCurrent()
            assertEquals(UploadResult.Refused503, upload.close())
            assertNull(up.begin("x", UploadCaptureKind.DICTATION))
        }

    @Test
    fun aParentCancelWhileFailWaitsForTheEarlyReplyPropagatesAndSettlesCancelled() =
        runTest {
            val transport = FakeTransport(failWritesFrom = 1, finishDelayMs = Long.MAX_VALUE)
            val scope = CoroutineScope(StandardTestDispatcher(testScheduler) + Job())
            val upload =
                MacAudioUploader(transport, scope, { currentTime })
                    .begin("x", UploadCaptureKind.DICTATION)!!
            runCurrent()
            upload.offer(chunk(1), 100)
            runCurrent()
            assertTrue(transport.streams[0].finished)
            scope.coroutineContext[Job]!!.cancel()
            runCurrent()
            assertEquals(UploadResult.Cancelled, upload.close())
            assertEquals(UploadState.CANCELLED, upload.state.value)
            assertTrue(transport.streams[0].aborted)
        }

    @Test
    fun aHangingFinishAfterABrokenWriteFallsThroughToALinkErrorAfterTheEarlyReplyWindow() =
        runTest {
            val transport = FakeTransport(failWritesFrom = 1, finishDelayMs = Long.MAX_VALUE)
            val upload = uploader(transport).begin("x", UploadCaptureKind.DICTATION)!!
            runCurrent()
            upload.offer(chunk(1), 100)
            runCurrent()
            advanceTimeBy(299)
            runCurrent()
            assertEquals(UploadState.OPEN, upload.state.value)
            advanceTimeBy(2)
            runCurrent()
            assertEquals(UploadState.FAILED, upload.state.value)
            assertEquals(UploadResult.Failed(UploadFailure.LINK_ERROR), upload.close())
            assertTrue(transport.streams[0].aborted)
        }

    @Test
    fun anEarly503ThatArrivesInsideTheWindowAfterABrokenWriteIsStillARefusal() =
        runTest {
            val transport = FakeTransport(failWritesFrom = 1, reply = UploadReply(503, ""), finishDelayMs = 200)
            val upload = uploader(transport).begin("x", UploadCaptureKind.DICTATION)!!
            runCurrent()
            upload.offer(chunk(1), 100)
            runCurrent()
            advanceTimeBy(201)
            runCurrent()
            assertEquals(UploadResult.Refused503, upload.close())
        }

    @Test
    fun a503IsARefusalAndTheNextCapturesSkipTheUploadFor30Seconds() =
        runTest {
            val transport = FakeTransport(reply = UploadReply(503, """{"error":"busy"}"""))
            val up = uploader(transport)
            assertEquals(UploadResult.Refused503, up.begin("x", UploadCaptureKind.DICTATION)!!.close())
            val seen = currentTime
            assertNull(up.begin("x", UploadCaptureKind.DICTATION))
            advanceTimeBy(29_999 - (currentTime - seen))
            assertNull(up.begin("x", UploadCaptureKind.DICTATION))
            advanceTimeBy(1)
            val next = up.begin("x", UploadCaptureKind.DICTATION)
            assertNotNull(next)
            runCurrent()
            assertEquals("the skipped captures opened nothing", 2, transport.opens)
            next!!.cancel()
        }

    @Test
    fun anOtherHttpErrorFailsWithoutMemory() =
        runTest {
            val transport = FakeTransport(reply = UploadReply(422, ""))
            val up = uploader(transport)
            val upload = up.begin("x", UploadCaptureKind.DICTATION)!!
            assertEquals(UploadResult.Failed(UploadFailure.HTTP_ERROR), upload.close())
            val next = up.begin("x", UploadCaptureKind.DICTATION)
            assertNotNull(next)
            next!!.cancel()
        }

    @Test
    fun aMalformedReplyFails() =
        runTest {
            val transport = FakeTransport(reply = UploadReply(200, "not json"))
            val upload = uploader(transport).begin("x", UploadCaptureKind.DICTATION)!!
            assertEquals(UploadResult.Failed(UploadFailure.BAD_RESPONSE), upload.close())
        }

    @Test
    fun aLateResponseAfterTheCallersTimeoutIsDiscardedAndTheStreamAborted() =
        runTest {
            val transport = FakeTransport(finishDelayMs = 2000)
            val upload = uploader(transport).begin("x", UploadCaptureKind.DICTATION)!!
            runCurrent()
            val early = withTimeoutOrNull(500) { upload.close() }
            assertNull(early)
            runCurrent()
            assertTrue(transport.streams[0].aborted)
            advanceTimeBy(3000)
            assertEquals(UploadState.CANCELLED, upload.state.value)
            assertEquals(UploadResult.Cancelled, upload.close())
        }

    @Test
    fun aCancelAbortsTheOpenStreamWithoutFinishingOrWaiting() =
        runTest {
            val transport = FakeTransport()
            val upload = uploader(transport).begin("x", UploadCaptureKind.DICTATION)!!
            runCurrent()
            upload.offer(chunk(1), 100)
            runCurrent()
            upload.cancel()
            runCurrent()
            assertTrue(transport.streams[0].aborted)
            assertFalse(transport.streams[0].finished)
            assertEquals(UploadResult.Cancelled, upload.close())
            assertFalse(upload.offer(chunk(2), 100))
        }

    @Test
    fun aCancelWhileTheTunnelIsStillOpeningNeverUsesTheLateStream() =
        runTest {
            val transport = FakeTransport(openDelayMs = 800)
            val upload = uploader(transport).begin("x", UploadCaptureKind.DICTATION)!!
            upload.offer(chunk(1), 100)
            advanceTimeBy(100)
            upload.cancel()
            advanceTimeBy(2000)
            assertEquals(UploadResult.Cancelled, upload.close())
            assertFalse(transport.openCompleted)
            assertEquals(emptyList<ByteArray>(), transport.written)
        }

    @Test
    fun fiveSecondsOfQueuedAudioIsAcceptedAndOneChunkMoreAbandonsTheUpload() =
        runTest {
            val transport = FakeTransport(openDelayMs = 900)
            val upload = uploader(transport).begin("x", UploadCaptureKind.DICTATION)!!
            repeat(50) { assertTrue("chunk $it", upload.offer(chunk(it), 100)) }
            assertEquals(UploadState.OPENING, upload.state.value)
            assertFalse(upload.offer(chunk(50), 100))
            assertEquals(UploadState.QUEUE_OVERFLOW, upload.state.value)
            assertEquals(UploadResult.Failed(UploadFailure.QUEUE_OVERFLOW), upload.close())
            advanceTimeBy(2000)
            assertFalse("the dropped queue is never sent", transport.openCompleted && transport.written.isNotEmpty())
        }

    @Test
    fun aCancelDiscardsTheQueuedChunksAtOnce() =
        runTest {
            val upload = uploader(FakeTransport(openDelayMs = 900)).begin("x", UploadCaptureKind.DICTATION)!!
            repeat(10) { upload.offer(chunk(it), 100) }
            assertTrue(upload.holdsQueuedChunks)
            upload.cancel()
            assertFalse(upload.holdsQueuedChunks)
        }

    @Test
    fun anOverflowDiscardsTheQueuedChunksAtOnce() =
        runTest {
            val upload = uploader(FakeTransport(openDelayMs = 900)).begin("x", UploadCaptureKind.DICTATION)!!
            repeat(50) { upload.offer(chunk(it), 100) }
            upload.offer(chunk(50), 100)
            assertFalse(upload.holdsQueuedChunks)
        }

    @Test
    fun anEncoderFailureDiscardsTheQueuedChunksAtOnce() =
        runTest {
            val upload = uploader(FakeTransport(openDelayMs = 900)).begin("x", UploadCaptureKind.DICTATION)!!
            repeat(10) { upload.offer(chunk(it), 100) }
            upload.failWith(UploadFailure.ENCODER_ERROR)
            assertFalse(upload.holdsQueuedChunks)
        }

    @Test
    fun anOverflowingUploadIsBucketedByTheAudioCapturedNotOnlyWhatWasQueued() =
        runTest {
            val events = mutableListOf<MacUploadEvent>()
            val transport = FakeTransport(openDelayMs = 900)
            val upload = uploader(transport, events).begin("x", UploadCaptureKind.DICTATION, opus)!!
            repeat(50) { upload.offer(chunk(it), 100) }
            // 5 s queued, then 6 s more arrive at once: over the cap, but the speaker spoke 11 s.
            assertFalse(upload.offer(chunk(51), 6_000))
            assertEquals(DurationBucket.OVER_10_S, events.single().durationBucket)
        }

    @Test
    fun theQueueDrainsOnceOpenSoALongCaptureIsNotAbandoned() =
        runTest {
            val transport = FakeTransport()
            val upload = uploader(transport).begin("x", UploadCaptureKind.DICTATION)!!
            runCurrent()
            repeat(200) {
                assertTrue(upload.offer(chunk(it), 100))
                runCurrent()
            }
            assertTrue(upload.close() is UploadResult.Ok)
            assertEquals(200, transport.written.size)
        }

    @Test
    fun theSetupTimeComesFromTheTransport() =
        runTest {
            val transport = FakeTransport(lastSetupMillis = 37)
            val up = uploader(transport)
            assertEquals(37L, up.lastSetupMillis)
            transport.lastSetupMillis = null
            assertNull(up.lastSetupMillis)
        }

    @Test
    fun theResponseLatencyRidesOnTheResultAndTheLog() =
        runTest {
            val log = mutableListOf<MacUploadEvent>()
            val transport = FakeTransport(reply = UploadReply(200, OK_BODY, responseLatencyMillis = 42))
            val upload = uploader(transport, log).begin("x", UploadCaptureKind.DICTATION)!!
            assertEquals(UploadResult.Ok("hello world", 1.5, responseLatencyMillis = 42), upload.close())
            assertEquals(42L, log.single().responseMillis)
        }

    @Test
    fun aConfirmationCaptureOpensNoUploadAndSendsNoBytes() =
        runTest {
            val transport = FakeTransport()
            val up = uploader(transport)
            assertNull(up.begin("x", UploadCaptureKind.CONFIRMATION))
            runCurrent()
            assertEquals(0, transport.opens)
            assertEquals(0, transport.writeAttempts)
            assertEquals(0, transport.streams.size)
        }

    private val opus = EncoderChoice(UploadCodec.OPUS, EncoderReason.OK)

    @Test
    fun oneEventPerUploadCarriesTheStageTimingsAndNoText() =
        runTest {
            val events = mutableListOf<MacUploadEvent>()
            val transport =
                FakeTransport(
                    openDelayMs = 20,
                    finishDelayMs = 300,
                    reply = UploadReply(200, OK_BODY, responseLatencyMillis = 31),
                )
            val upload =
                uploader(transport, events)
                    .begin(OggOpusUploadEncoder.CONTENT_TYPE, UploadCaptureKind.DICTATION, opus)!!
            advanceTimeBy(20)
            runCurrent()
            upload.offer(ByteArray(40), 1_500)
            advanceTimeBy(100)
            upload.offer(ByteArray(2), 500)
            runCurrent()
            upload.close()
            val event = events.single()
            assertEquals(
                MacUploadEvent(
                    atMillis = 1_000L + currentTime,
                    encoder = UploadCodec.OPUS,
                    encoderReason = EncoderReason.OK,
                    bytes = 42L,
                    durationBucket = DurationBucket.FROM_1_TO_3_S,
                    outcome = UploadOutcome.OK,
                    setupMillis = 20L,
                    writeMillis = 100L,
                    responseMillis = 31L,
                    waitMillis = 300L,
                    chunks = 2,
                ),
                event,
            )
            assertFalse(Json.encodeToString(DiagnosticsEvent.serializer(), event).contains("hello"))
        }

    @Test
    fun a503WritesOneRefusedEvent() =
        runTest {
            val events = mutableListOf<MacUploadEvent>()
            val transport = FakeTransport(reply = UploadReply(503, "{}", responseLatencyMillis = 7))
            val upload = uploader(transport, events).begin("x", UploadCaptureKind.DICTATION, opus)!!
            runCurrent()
            upload.offer(chunk(1), 400)
            assertEquals(UploadResult.Refused503, upload.close())
            upload.close()
            val event = events.single()
            assertEquals(UploadOutcome.REFUSED_503, event.outcome)
            assertEquals(DurationBucket.UNDER_1_S, event.durationBucket)
            assertEquals(7L, event.responseMillis)
            assertEquals(1, event.chunks)
        }

    @Test
    fun anEncoderFailureAbortsTheConnectionAndWritesOneEventWithUnreachedStagesNull() =
        runTest {
            val events = mutableListOf<MacUploadEvent>()
            val transport = FakeTransport(finishDelayMs = 5_000)
            val upload = uploader(transport, events).begin("x", UploadCaptureKind.DICTATION, opus)!!
            runCurrent()
            upload.offer(chunk(1), 100)
            runCurrent()
            upload.failWith(UploadFailure.ENCODER_ERROR)
            runCurrent()
            upload.cancel()
            assertEquals(UploadResult.Failed(UploadFailure.ENCODER_ERROR), upload.close())
            assertTrue(transport.streams.single().aborted)
            assertFalse(transport.streams.single().finished)
            val event = events.single()
            assertEquals(UploadOutcome.FAILED_ENCODER_ERROR, event.outcome)
            assertNull(event.writeMillis)
            assertNull(event.waitMillis)
            assertNull(event.responseMillis)
            assertEquals(1, event.chunks)
        }

    @Test
    fun aCancelledUploadWritesOneEventEvenBeforeTheStreamOpened() =
        runTest {
            val events = mutableListOf<MacUploadEvent>()
            val upload =
                uploader(FakeTransport(openDelayMs = 500), events)
                    .begin("x", UploadCaptureKind.DICTATION, opus)!!
            runCurrent()
            upload.cancel()
            runCurrent()
            upload.cancel()
            val event = events.single()
            assertEquals(UploadOutcome.CANCELLED, event.outcome)
            assertNull(event.setupMillis)
            assertEquals(0, event.chunks)
        }

    @Test
    fun everyUploadResultMapsToOneClosedOutcome() {
        assertEquals(UploadOutcome.FAILED_QUEUE_OVERFLOW, UploadResult.Failed(UploadFailure.QUEUE_OVERFLOW).outcome)
        assertEquals(UploadOutcome.FAILED_OPEN_TIMEOUT, UploadResult.Failed(UploadFailure.OPEN_TIMEOUT).outcome)
        assertEquals(UploadOutcome.FAILED_HTTP_ERROR, UploadResult.Failed(UploadFailure.HTTP_ERROR).outcome)
        assertEquals(UploadOutcome.EMPTY, UploadResult.Empty.outcome)
    }

    @Test
    fun closeTwiceReturnsTheSameResult() =
        runTest {
            val upload = uploader(FakeTransport()).begin("x", UploadCaptureKind.DICTATION)!!
            val first = upload.close()
            assertEquals(first, upload.close())
        }

    @Test
    fun anAnswerWithNoStatusLineIsALinkError() =
        runTest {
            val transport = FakeTransport(reply = UploadReply(UploadReply.NO_STATUS, ""))
            val up = uploader(transport)
            val first = up.begin("x", UploadCaptureKind.DICTATION)!!
            assertEquals(UploadResult.Failed(UploadFailure.LINK_ERROR), first.close())
            val next = up.begin("x", UploadCaptureKind.DICTATION)
            assertNotNull("no refusal memory for a dropped link", next?.also { it.cancel() })
        }
}
