// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import android.util.Log
import com.doyledit.sotto.voice.enroll.SpeakerEmbedder
import com.doyledit.sotto.voice.enroll.Voiceprint

/**
 * The last check between a spotted "Hey Sotto" and opening a voice turn (issue #390). By default
 * every detection passes; the optional voice-match gate ([SpeakerVerifyingGate]) makes a
 * detection also have to sound like the enrolled owner.
 *
 * It is deliberately a personalization gate, not authentication: a short wake phrase is little
 * audio to verify a speaker on, and any such check is defeatable by a recording. The per-use
 * tool-consent layer stays the real gate for sensitive actions.
 */
fun interface WakeGate {
    /**
     * Whether this detection may open a voice turn.
     *
     * Arguments:
     *     window: The trailing raw-audio window the wake fired on (16 kHz mono, ~1.5 s).
     *
     * Returns: true to signal the wake, false to suppress it.
     */
    fun allow(window: FloatArray): Boolean

    /**
     * The voice-match similarity of the last [allow] call, for the diagnostics log (issue #464).
     * Null for a gate that does not score, and when the last call fell open without a score.
     */
    val lastScore: Float? get() = null

    /** Release any native resources the gate holds (a speaker embedder). Default: nothing. */
    fun close() {}

    companion object {
        /** The default: no extra gate, every detection is honored. */
        val ALLOW_ALL: WakeGate = WakeGate { true }
    }
}

/**
 * A [WakeGate] that admits a detection only when the buffered window's speaker embedding is at
 * least [threshold] cosine-similar to the enrolled [voiceprint]. The embedder is built lazily on
 * the first detection (and reused), so arming the wake word with voice match on does not load the
 * speaker model until a wake actually fires; a phone with no speaker model (the factory returns
 * null) falls open, matching "voice match is optional, the wake word always works".
 *
 * Arguments:
 *     voiceprints: The enrolled owner's voiceprint set (clean utterances plus augmented variants),
 *         scored max-cosine so a wake in a noisy room still matches one of them.
 *     threshold: The minimum cosine similarity to accept.
 *     embedderFactory: Builds the speaker embedder on first use; null when unavailable.
 */
class SpeakerVerifyingGate(
    private val voiceprints: Array<FloatArray>,
    private val threshold: Float,
    private val embedderFactory: () -> SpeakerEmbedder?,
) : WakeGate {
    private var resolved = false
    private var embedder: SpeakerEmbedder? = null

    @Volatile
    override var lastScore: Float? = null
        private set

    @Synchronized
    override fun allow(window: FloatArray): Boolean {
        lastScore = null
        val active = embedderOrNull() ?: return true
        // Fall open on any embedding failure (shape mismatch, OOM, a partial window): the gate is
        // optional personalization, and a throw here would otherwise unwind the whole wake loop and
        // disable "Hey Sotto" until the service is re-armed. A missing embedding admits, so does a
        // failed one.
        return runCatching { admits(active.embed(window)) }
            .getOrElse {
                Log.w(TAG, "voice-match embedding failed; letting the wake through", it)
                true
            }
    }

    @Synchronized
    override fun close() {
        embedder?.release()
        embedder = null
        resolved = false
    }

    private fun admits(embedding: FloatArray): Boolean {
        if (embedding.isEmpty() || voiceprints.isEmpty() || embedding.size != voiceprints[0].size) {
            Log.w(TAG, "speaker embedding was empty or mismatched; letting the wake through")
            return true
        }
        val similarity = Voiceprint.maxSimilarity(embedding, voiceprints)
        lastScore = similarity
        val admitted = similarity >= threshold
        Log.i(TAG, "voice match ${if (admitted) "accepted" else "rejected"} (similarity $similarity)")
        return admitted
    }

    // Built once, on the first detection. A null factory result (no model staged) is cached too,
    // so the gate falls open permanently rather than retrying the load on every wake.
    private fun embedderOrNull(): SpeakerEmbedder? {
        if (!resolved) {
            embedder = runCatching(embedderFactory).getOrNull()
            resolved = true
        }
        return embedder
    }

    private companion object {
        const val TAG = "SottoWakeGate"
    }
}
