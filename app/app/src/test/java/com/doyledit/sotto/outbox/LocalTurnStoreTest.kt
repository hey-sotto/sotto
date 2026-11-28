// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.outbox

import com.doyledit.sotto.storekey.AesGcmKeyWrapper
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import javax.crypto.KeyGenerator

class LocalTurnStoreTest {
    @get:Rule val folder = TemporaryFolder()

    private val key by lazy { KeyGenerator.getInstance("AES").apply { init(AES_BITS) }.generateKey() }

    private fun sealed() = WrappedFileLocalTurnStore(folder.root.resolve("q.enc"), AesGcmKeyWrapper(key))

    private val snapshot =
        OutboxSnapshot(
            turns =
                listOf(
                    QueuedLocalTurn(
                        LocalTurnRecord("turn-0001", 1.5, "set a timer for five minutes", "Timer set.", null),
                        key = "k",
                        chatId = "c",
                        projectId = "p",
                        wake = true,
                        peer = "peer",
                    ),
                ),
            halted = "peer|7",
        )

    @Test
    fun aSavedQueueReadsBackExactly() {
        sealed().save(snapshot)
        assertEquals(snapshot, sealed().load())
    }

    @Test
    fun whatTheOwnerSaidIsNotOnDiskInThePlain() {
        sealed().save(snapshot)
        val bytes = folder.root.resolve("q.enc").readBytes().toString(Charsets.ISO_8859_1)
        assertFalse(bytes.contains("timer"))
        assertFalse(bytes.contains("Timer set"))
    }

    @Test
    fun aMissingOrUnreadableFileReadsAsEmpty() {
        assertEquals(OutboxSnapshot(), sealed().load())
        folder.root.resolve("q.enc").writeBytes(ByteArray(40) { it.toByte() })
        assertEquals(OutboxSnapshot(), sealed().load())
    }

    @Test
    fun clearDeletesTheFile() {
        sealed().save(snapshot)
        sealed().clear()
        assertFalse(folder.root.resolve("q.enc").exists())
        assertTrue(sealed().load().turns.isEmpty())
    }

    private companion object {
        const val AES_BITS = 256
    }
}
