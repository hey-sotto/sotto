// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.currentTime
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class MacTranscriberTest {
    private val frame = FloatArray(1600)

    private class Rig(
        val transport: ScriptedTransport,
        val policy: FakePolicy,
        val probe: FakeHealthProbe,
        val link: MacLinkStatus,
        val encoders: MutableList<CountingEncoder>,
        val transcriber: UploadingMacTranscriber,
    )

    private fun TestScope.rig(
        transport: ScriptedTransport = ScriptedTransport(),
        enabled: Boolean = true,
        health: LinkHealth? = LinkHealth(rttMillis = 20, sttAvailable = true),
    ): Rig {
        val policy = FakePolicy(enabled)
        val probe = FakeHealthProbe(health)
        val link = MacLinkStatus(probe) { currentTime }
        val encoders = mutableListOf<CountingEncoder>()
        val uploader = MacAudioUploader(transport, this, { currentTime })
        val transcriber =
            UploadingMacTranscriber(
                policy = policy,
                link = link,
                uploader = uploader,
                newEncoder = { CountingEncoder().also { encoders += it } },
                scope = this,
                clock = { currentTime },
            )
        return Rig(transport, policy, probe, link, encoders, transcriber)
    }

    private suspend fun Rig.speak(kind: UploadCaptureKind = UploadCaptureKind.DICTATION): MacSttReport? {
        val capture = transcriber.begin(kind)
        repeat(10) { capture.offer(frame) }
        capture.endOfSpeech()
        return capture.await()
    }

    @Test
    fun theMacTextWinsAndTheReportCarriesTimings() =
        runTest {
            val rig = rig()
            val report = rig.speak()!!
            assertEquals(MacSttOutcome.OK, report.outcome)
            assertEquals("Text Tom, how are you?", report.text)
            assertEquals(31L, report.responseMillis)
            assertTrue(rig.transport.bytesWritten > 0)
            assertTrue(rig.encoders.single().released)
        }

    @Test
    fun anEmptyAnswerIsEmptyWithNoText() =
        runTest {
            val rig = rig(ScriptedTransport(reply = UploadReply(200, """{"text":"","duration":0.4}""")))
            val report = rig.speak()!!
            assertEquals(MacSttOutcome.EMPTY, report.outcome)
            assertNull(report.text)
        }

    @Test
    fun aMalformedAnswerIsFailed() =
        runTest {
            val rig = rig(ScriptedTransport(reply = UploadReply(200, "not json")))
            val report = rig.speak()!!
            assertEquals(MacSttOutcome.FAILED, report.outcome)
            assertNull(report.text)
        }

    @Test
    fun a503IsRefusedAndTheNextCaptureSkipsTheUploadFor30Seconds() =
        runTest {
            val rig = rig(ScriptedTransport(reply = UploadReply(503, "{}")))
            assertEquals(MacSttOutcome.REFUSED, rig.speak()!!.outcome)
            val opensAfterFirst = rig.transport.opens
            val second = rig.speak()!!
            assertEquals(MacSttOutcome.REFUSED, second.outcome)
            assertEquals(opensAfterFirst, rig.transport.opens)
            advanceTimeBy(30_001)
            rig.transport.reply = UploadReply(200, MAC_OK_BODY)
            assertEquals(MacSttOutcome.OK, rig.speak()!!.outcome)
        }

    @Test
    fun aSlowMacTimesOutAtTheRuleAndALateAnswerIsDiscarded() =
        runTest {
            val rig = rig(ScriptedTransport(finishDelayMs = 5_000))
            val started = currentTime
            val report = rig.speak()!!
            // 1.0 s of speech: 350 + 50 + 2 x 0 (no measurement, working RTT 25 ms) = 450 ms.
            assertEquals(MacSttOutcome.TIMEOUT, report.outcome)
            assertNull(report.text)
            assertEquals(450L, currentTime - started)
            assertEquals(450L, report.waitMillis)
            assertTrue(rig.transport.streams.single().aborted)
            advanceTimeBy(10_000)
            runCurrent()
        }

    @Test
    fun theMeasuredRttLengthensTheWait() =
        runTest {
            val rig = rig(ScriptedTransport(finishDelayMs = 5_000))
            rig.link.refresh()
            val started = currentTime
            rig.speak()
            // 350 + 50 + 2 x 20 = 440 ms.
            assertEquals(440L, currentTime - started)
        }

    @Test
    fun aLinkDropMidUtteranceIsFailedWithNoRetry() =
        runTest {
            val rig = rig(ScriptedTransport(failWrites = true))
            val report = rig.speak()!!
            assertEquals(MacSttOutcome.FAILED, report.outcome)
            assertEquals(1, rig.transport.opens)
        }

    @Test
    fun aCancelledCaptureClosesTheUploadAndReportsCancelled() =
        runTest {
            val rig = rig(ScriptedTransport(finishDelayMs = 5_000))
            val capture = rig.transcriber.begin(UploadCaptureKind.DICTATION)
            repeat(3) { capture.offer(frame) }
            runCurrent()
            capture.cancel()
            runCurrent()
            assertEquals(MacSttOutcome.CANCELLED, capture.await()!!.outcome)
            assertTrue(rig.transport.streams.single().aborted)
            assertTrue(rig.encoders.single().released)
        }

    @Test
    fun aConfirmationCaptureOpensNothingAndSendsNoBytes() =
        runTest {
            val rig = rig()
            val report = rig.speak(UploadCaptureKind.CONFIRMATION)
            runCurrent()
            assertNull(report)
            assertEquals(0, rig.transport.opens)
            assertEquals(0, rig.transport.bytesWritten)
            assertTrue(rig.encoders.isEmpty())
        }

    @Test
    fun aDisabledPolicyOpensNothing() =
        runTest {
            val rig = rig(enabled = false)
            val report = rig.speak()!!
            runCurrent()
            assertEquals(MacSttOutcome.SKIPPED_DISABLED, report.outcome)
            assertEquals(0, rig.transport.opens)
        }

    @Test
    fun anRttOver150SkipsTheUpload() =
        runTest {
            val rig = rig(health = LinkHealth(rttMillis = 200, sttAvailable = true))
            rig.link.refresh()
            assertEquals(MacSttOutcome.SKIPPED_RTT, rig.speak()!!.outcome)
            assertEquals(0, rig.transport.opens)
        }

    @Test
    fun anUnavailableOrUnprobeableMacSkipsTheUpload() =
        runTest {
            val rig = rig(health = null)
            rig.link.refresh()
            assertEquals(MacSttOutcome.SKIPPED_UNAVAILABLE, rig.speak()!!.outcome)
            assertEquals(0, rig.transport.opens)
        }

    @Test
    fun noMeasurementYetStillUploads() =
        runTest {
            val rig = rig()
            assertEquals(0, rig.probe.calls)
            assertEquals(MacSttOutcome.OK, rig.speak()!!.outcome)
        }

    @Test
    fun everyOpenedEncoderIsReleasedWhateverTheOutcome() =
        runTest {
            val rig = rig(ScriptedTransport(finishDelayMs = 5_000))
            rig.speak()
            val cancelled = rig.transcriber.begin(UploadCaptureKind.DICTATION)
            cancelled.cancel()
            cancelled.await()
            runCurrent()
            assertTrue(rig.encoders.isNotEmpty())
            assertFalse(rig.encoders.any { !it.released })
        }

    @Test
    fun aDefaultOnPolicyOnAnUnpairedPhoneUploadsNothingAndProbesNothing() =
        runTest {
            // Nothing stored: the real policy reads on. The link has no paired Mac (no health).
            val policy = PreferenceMacTranscriptionPolicy(com.doyledit.sotto.settings.FakePreferenceBackend())
            assertTrue(policy.enabled())
            val probe = FakeHealthProbe(null)
            val link = MacLinkStatus(probe) { currentTime }
            val transport = ScriptedTransport()
            val transcriber =
                UploadingMacTranscriber(
                    policy = policy,
                    link = link,
                    uploader = MacAudioUploader(transport, this, { currentTime }),
                    newEncoder = { CountingEncoder() },
                    scope = this,
                    clock = { currentTime },
                )
            link.refresh()
            val capture = transcriber.begin(UploadCaptureKind.DICTATION)
            repeat(10) { capture.offer(frame) }
            capture.endOfSpeech()
            assertEquals(MacSttOutcome.SKIPPED_UNAVAILABLE, capture.await()!!.outcome)
            runCurrent()
            assertEquals(0, transport.opens)
            assertEquals(1, probe.calls)
        }

    @Test
    fun aMacWithoutTheRecognizerSkipsTheUploadEvenWhenTheToggleIsOn() =
        runTest {
            val rig = rig(health = LinkHealth(rttMillis = 20, sttAvailable = false))
            rig.link.refresh()
            assertEquals(MacSttOutcome.SKIPPED_UNAVAILABLE, rig.speak()!!.outcome)
            assertEquals(0, rig.transport.opens)
        }
}
