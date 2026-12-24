// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.currentTime
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** The whole dictation path on the JVM: capture kind, frames, endpoint, merge. */
@OptIn(ExperimentalCoroutinesApi::class)
class MacDictationFlowTest {
    private val frame = FloatArray(1600)
    private val identity: (String) -> String = { it }

    private fun TestScope.transcriber(
        transport: ScriptedTransport,
        enabled: Boolean = true,
    ): UploadingMacTranscriber =
        UploadingMacTranscriber(
            policy = FakePolicy(enabled),
            link = MacLinkStatus(FakeHealthProbe(LinkHealth(20, true))) { currentTime },
            uploader = MacAudioUploader(transport, this, { currentTime }),
            newEncoder = { CountingEncoder() },
            scope = this,
            clock = { currentTime },
        )

    private suspend fun MacDictationFlow.speakAndResolve(): MacResolution {
        repeat(10) { offer(frame) }
        endOfSpeech()
        return resolve("TEXT TOM", { "Text Tom." }, identity)
    }

    @Test
    fun aConfirmationCaptureOpensNoUploadAndSendsNoBytesThroughTheWholePath() =
        runTest {
            val transport = ScriptedTransport()
            val flow = MacDictationFlow(transcriber(transport), contactBias = false)
            val resolution = flow.speakAndResolve()
            runCurrent()
            assertEquals(0, transport.opens)
            assertEquals(0, transport.bytesWritten)
            assertNull(resolution.report)
            assertEquals("Text Tom.", resolution.finalText)
            assertEquals(UploadCaptureKind.CONFIRMATION, MacDictationFlow.kindFor(false))
        }

    @Test
    fun aDictationCaptureUsesTheMacText() =
        runTest {
            val flow = MacDictationFlow(transcriber(ScriptedTransport()), contactBias = true)
            val resolution = flow.speakAndResolve()
            assertEquals(MacSttOutcome.OK, resolution.report!!.outcome)
            assertEquals("Text Tom, how are you?", resolution.finalText)
            assertEquals("TEXT TOM HOW ARE YOU", resolution.rawFull)
        }

    @Test
    fun aTimeoutKeepsThePhoneTextAndALateAnswerNeverChangesIt() =
        runTest {
            val transport = ScriptedTransport(finishDelayMs = 5_000)
            val flow = MacDictationFlow(transcriber(transport), contactBias = true)
            val resolution = flow.speakAndResolve()
            assertEquals(MacSttOutcome.TIMEOUT, resolution.report!!.outcome)
            assertEquals("Text Tom.", resolution.finalText)
            advanceTimeBy(10_000)
            runCurrent()
            assertEquals("Text Tom.", resolution.finalText)
            assertTrue(transport.streams.single().aborted)
        }

    @Test
    fun cancellingTheCoroutineSuspendedInResolveCancelsItInsteadOfPublishing() =
        runTest {
            val flow = MacDictationFlow(transcriber(ScriptedTransport(finishDelayMs = 5_000)), contactBias = true)
            repeat(10) { flow.offer(frame) }
            flow.endOfSpeech()
            var published = false
            val job =
                launch {
                    flow.resolve("TEXT TOM", { "Text Tom." }, identity)
                    published = true
                }
            runCurrent()
            job.cancel()
            runCurrent()
            assertTrue(job.isCancelled)
            assertTrue(!published)
        }

    @Test
    fun aDisabledPolicyKeepsThePhoneTextAndOpensNothing() =
        runTest {
            val transport = ScriptedTransport()
            val flow = MacDictationFlow(transcriber(transport, enabled = false), contactBias = true)
            val resolution = flow.speakAndResolve()
            assertEquals(MacSttOutcome.SKIPPED_DISABLED, resolution.report!!.outcome)
            assertEquals(0, transport.opens)
            assertEquals("Text Tom.", resolution.finalText)
        }

    @Test
    fun aCancelledCaptureReportsCancelledAndAbortsTheUpload() =
        runTest {
            val transport = ScriptedTransport(finishDelayMs = 5_000)
            val flow = MacDictationFlow(transcriber(transport), contactBias = true)
            repeat(3) { flow.offer(frame) }
            runCurrent()
            flow.cancel()
            runCurrent()
            val resolution = flow.resolve(null, { null }, identity)
            assertEquals(MacSttOutcome.CANCELLED, resolution.report!!.outcome)
            assertNull(resolution.finalText)
            assertTrue(transport.streams.single().aborted)
        }

    @Test
    fun macTextOnlyIsUsedWhenThePhoneRecognizerGaveNothing() =
        runTest {
            val flow = MacDictationFlow(transcriber(ScriptedTransport()), contactBias = true)
            repeat(10) { flow.offer(frame) }
            flow.endOfSpeech()
            val resolution = flow.resolve(null, { null }, identity)
            assertEquals("Text Tom, how are you?", resolution.finalText)
        }

    @Test
    fun aMalformedMacAnswerKeepsThePhoneText() =
        runTest {
            val transport = ScriptedTransport(reply = UploadReply(200, "{oops"))
            val flow = MacDictationFlow(transcriber(transport), contactBias = true)
            val resolution = flow.speakAndResolve()
            assertEquals(MacSttOutcome.FAILED, resolution.report!!.outcome)
            assertEquals("Text Tom.", resolution.finalText)
        }

    @Test
    fun theEncoderFailingOnTheMacSideLeavesThePhoneTextInPlace() =
        runTest {
            val transport = ScriptedTransport()
            val failures = mutableListOf<Unit>()
            val transcriber =
                UploadingMacTranscriber(
                    policy = FakePolicy(true),
                    link = MacLinkStatus(FakeHealthProbe(LinkHealth(20, true))) { currentTime },
                    uploader = MacAudioUploader(transport, this, { currentTime }),
                    newEncoder = { CountingEncoder(failAtFrame = 4) },
                    scope = this,
                    clock = { currentTime },
                    onEncoderFailure = { failures += Unit },
                )
            val flow = MacDictationFlow(transcriber, contactBias = true)
            val resolution = flow.speakAndResolve()
            assertEquals(MacSttOutcome.FAILED, resolution.report!!.outcome)
            assertEquals("Text Tom.", resolution.finalText)
            assertEquals("TEXT TOM", resolution.rawFull)
            assertEquals(1, failures.size)
            assertTrue(transport.streams.single().aborted)
        }
}
