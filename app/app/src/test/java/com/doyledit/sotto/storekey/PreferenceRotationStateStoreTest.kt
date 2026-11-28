// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import com.doyledit.sotto.settings.FakePreferenceBackend
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PreferenceRotationStateStoreTest {
    // An apply() is queued and a low-memory kill does not flush it: the obligation to back the new
    // key up would be lost silently. The flags written before the rename go through the flushed write.
    @Test
    fun owingAPromotionWritesBothFlagsThroughTheFlushedWrite() {
        val backend = FakePreferenceBackend()
        val store = PreferenceRotationStateStore(backend)

        store.owePromotion(confirm = true)

        assertEquals(setOf("backup_owed", "confirm_owed"), backend.syncWrites.toSet())
        assertTrue(store.backupOwed && store.confirmOwed)
    }

    @Test
    fun owingWithoutAConfirmLeavesTheConfirmAlone() {
        val backend = FakePreferenceBackend()
        val store = PreferenceRotationStateStore(backend)

        store.owePromotion(confirm = false)

        assertEquals(listOf("backup_owed"), backend.syncWrites)
        assertTrue(store.backupOwed)
        assertFalse(store.confirmOwed)
    }

    @Test
    fun owingAPromotionRecordsTheMacThatRotated() {
        val store = PreferenceRotationStateStore(FakePreferenceBackend())
        store.pendingPeer = "mac-a"

        store.owePromotion(confirm = true)

        assertEquals("mac-a", store.owedPeer)
    }

    @Test
    fun thePendingMacIsKeptAndCleared() {
        val store = PreferenceRotationStateStore(FakePreferenceBackend())

        store.pendingPeer = "mac-a"
        assertEquals("mac-a", store.pendingPeer)
        store.pendingPeer = null
        assertEquals(null, store.pendingPeer)
    }
}
