// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

/** What one health probe learned: the steady-state round trip and whether the Mac can transcribe. */
data class LinkHealth(val rttMillis: Long, val sttAvailable: Boolean)

/** One probe of the Mac's `GET /health/ready` over the data plane. */
fun interface LinkHealthProbe {
    /** The answer, or null when the probe failed (no pairing, no link, bad reply). */
    suspend fun check(): LinkHealth?
}

/** Why a capture's Mac transcription happened or did not. These are the `mac_stt` log words. */
@Serializable
enum class MacSttOutcome {
    @SerialName("ok")
    OK,

    @SerialName("timeout")
    TIMEOUT,

    @SerialName("empty")
    EMPTY,

    @SerialName("refused")
    REFUSED,

    @SerialName("failed")
    FAILED,

    @SerialName("skipped_rtt")
    SKIPPED_RTT,

    @SerialName("skipped_unavailable")
    SKIPPED_UNAVAILABLE,

    @SerialName("skipped_disabled")
    SKIPPED_DISABLED,

    @SerialName("cancelled")
    CANCELLED,
}

/** The wait rule of `docs/specs/audio.md` section 12.4. */
object MacTimeout {
    private const val BASE_MS = 350L
    private const val PER_SPEECH_SECOND_MS = 50.0
    private const val CAP_MS = 900L

    /**
     * Arguments:
     *     speechSeconds: How much audio the upload carried.
     *     rttMillis: One link round trip; the rule adds two of them.
     *
     * Returns:
     *     Milliseconds to wait from the body's close: 350 + 50 per second + 2 x RTT, at most 900.
     */
    fun millis(
        speechSeconds: Double,
        rttMillis: Long,
    ): Long = (BASE_MS + (PER_SPEECH_SECOND_MS * speechSeconds).toLong() + 2 * rttMillis).coerceAtMost(CAP_MS)
}

/**
 * The cached answer of the background health probe. Capture start only reads it ([gate],
 * [workingRttMillis]); [refresh] is called from a background refresher, never from a capture.
 *
 * - No answer, or one older than 60 s, means proceed and assume 25 ms.
 * - A measured RTT over 150 ms skips the upload.
 * - A fresh answer with `stt_available` false, or a fresh failed probe, skips it as unavailable.
 *
 * `UploadTransport.lastSetupMillis` is dial and setup time and never feeds this.
 *
 * Arguments:
 *     probe: Asks the Mac.
 *     clock: Monotonic milliseconds.
 */
class MacLinkStatus(
    private val probe: LinkHealthProbe,
    private val clock: () -> Long,
) {
    private class Sample(val health: LinkHealth?, val at: Long)

    @Volatile private var sample: Sample? = null

    /** Probe now and cache the answer with its time. */
    suspend fun refresh() {
        val health = probe.check()
        sample = Sample(health, clock())
    }

    private fun fresh(): Sample? = sample?.takeIf { clock() - it.at <= STALE_MS }

    /** The fresh measured RTT, or null when none or stale. */
    fun measuredRttMillis(): Long? = fresh()?.health?.rttMillis

    /** The RTT the timeout rule uses: the measured one, else 25 ms. */
    fun workingRttMillis(): Long = measuredRttMillis() ?: DEFAULT_RTT_MS

    /** The skip outcome for the next capture, or null to upload. */
    fun gate(): MacSttOutcome? {
        val current = fresh() ?: return null
        val health = current.health
        return when {
            health == null || !health.sttAvailable -> MacSttOutcome.SKIPPED_UNAVAILABLE
            health.rttMillis > SKIP_RTT_MS -> MacSttOutcome.SKIPPED_RTT
            else -> null
        }
    }

    companion object {
        /** A measurement older than this is ignored. */
        const val STALE_MS = 60_000L

        /** The working RTT before the first measurement lands. */
        const val DEFAULT_RTT_MS = 25L

        /** Above this the phone keeps its own text. */
        const val SKIP_RTT_MS = 150L

        /** How often the background refresher probes while the app is in use. */
        const val REFRESH_MS = 30_000L
    }
}
