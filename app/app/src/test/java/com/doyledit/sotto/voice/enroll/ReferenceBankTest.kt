// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.enroll

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Test
import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * The SVR1 reference-bank codec (issue #390): the bundled asset the app reads to gauge a voice's
 * distinctiveness. A wrong header or a truncated file must be rejected rather than misread into
 * garbage embeddings.
 */
class ReferenceBankTest {
    private fun svr1(rows: Array<FloatArray>): ByteArray {
        val dim = rows.first().size
        val buf = ByteBuffer.allocate(8 + 8 + rows.size * dim * 4).order(ByteOrder.LITTLE_ENDIAN)
        buf.put("SVR1".toByteArray(Charsets.US_ASCII))
        buf.putInt(rows.size)
        buf.putInt(dim)
        rows.forEach { r -> r.forEach { buf.putFloat(it) } }
        return buf.array()
    }

    @Test
    fun decodesRowsInOrder() {
        val rows = arrayOf(floatArrayOf(0.1f, 0.2f, 0.3f), floatArrayOf(-0.4f, 0.5f, 0.6f))

        val decoded = ReferenceBank.decode(svr1(rows))

        assertEquals(2, decoded.size)
        assertArrayEquals(rows[0], decoded[0], 0f)
        assertArrayEquals(rows[1], decoded[1], 0f)
    }

    @Test(expected = IllegalArgumentException::class)
    fun rejectsAWrongMagic() {
        val bytes = svr1(arrayOf(floatArrayOf(1f, 2f))).copyOf()
        bytes[0] = 'X'.code.toByte()
        ReferenceBank.decode(bytes)
    }
}
