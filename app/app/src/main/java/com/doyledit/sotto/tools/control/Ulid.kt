// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools.control

import java.security.SecureRandom

/**
 * A minimal ULID generator for control-message ids (docs/specs/tools.md section 3.2,
 * "ULID recommended"). A ULID is a 48-bit millisecond timestamp followed by 80 bits of
 * randomness, Crockford base32 encoded, so ids are unique and lexicographically sortable
 * by creation time. Only generation is needed here; the peer treats the id as opaque.
 */
object Ulid {
    private const val ENCODING = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    private const val TIME_CHARS = 10
    private const val RANDOM_CHARS = 16
    private val random = SecureRandom()

    /** Generate a new 26-character ULID string. */
    fun next(): String {
        val now = System.currentTimeMillis()
        val out = CharArray(TIME_CHARS + RANDOM_CHARS)
        var time = now
        for (i in TIME_CHARS - 1 downTo 0) {
            out[i] = ENCODING[(time and 0x1F).toInt()]
            time = time shr 5
        }
        for (i in TIME_CHARS until out.size) {
            out[i] = ENCODING[random.nextInt(ENCODING.length)]
        }
        return String(out)
    }
}
