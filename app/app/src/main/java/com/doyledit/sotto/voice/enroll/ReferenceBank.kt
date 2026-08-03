// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.enroll

import android.content.res.AssetManager
import android.util.Log
import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * The bundled bank of reference voiceprints (issue #390): many distinct speakers' "Hey Sotto"
 * embeddings, produced by `scripts/wakeword/voicematch_build_refs.py` with the same d-vector model
 * the app runs. It exists so enrollment can tell the owner how distinct their voice is from a set
 * of other voices (the "voice match strength" readout), and so their per-user threshold can be set
 * just above the nearest of those voices.
 *
 * The on-disk format is `SVR1` little-endian: the 4-byte magic, an int32 speaker count, an int32
 * embedding dim, then count*dim float32 rows, each an L2-normalized embedding.
 */
object ReferenceBank {
    const val ASSET: String = "oww/voicematch_refs.bin"

    private const val TAG = "SottoVoiceRefs"
    private val MAGIC = byteArrayOf('S'.code.toByte(), 'V'.code.toByte(), 'R'.code.toByte(), '1'.code.toByte())

    /**
     * Load the reference embeddings, or null when the asset is absent or malformed (voice match's
     * strength readout simply hides, exactly as it degrades without the model).
     *
     * Arguments:
     *     assets: The app's asset manager.
     */
    fun fromAssetsOrNull(assets: AssetManager): Array<FloatArray>? =
        runCatching {
            val bytes = assets.open(ASSET).use { it.readBytes() }
            decode(bytes)
        }.getOrElse {
            Log.i(TAG, "voice-match reference bank unavailable", it)
            null
        }

    /** Decode an SVR1 blob. Internal so the format is unit-tested without an [AssetManager]. */
    internal fun decode(bytes: ByteArray): Array<FloatArray> {
        val buffer = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN)
        val magic = ByteArray(MAGIC.size).also { buffer.get(it) }
        require(magic.contentEquals(MAGIC)) { "not an SVR1 reference bank" }
        val count = buffer.int
        val dim = buffer.int
        require(count in 1..MAX_ROWS && dim in 1..MAX_DIM) { "implausible reference bank header" }
        val floats = buffer.asFloatBuffer()
        return Array(count) { FloatArray(dim).also { floats.get(it) } }
    }

    private const val MAX_ROWS = 100_000
    private const val MAX_DIM = 4_096
}
