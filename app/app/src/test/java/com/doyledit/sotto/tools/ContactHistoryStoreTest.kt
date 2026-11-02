// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import com.doyledit.sotto.settings.FakePreferenceBackend
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** Sotto's own text and call history (issue #450): counted per contact, bounded, erasable. */
class ContactHistoryStoreTest {
    private var clock = 1_000L
    private val prefs = FakePreferenceBackend()
    private val store = ContactHistoryStore(prefs) { clock }

    @Test
    fun startsEmpty() {
        assertTrue(store.uses().isEmpty())
    }

    @Test
    fun countsEachUseAndStampsTheLatest() {
        store.record("mom")
        clock = 2_000L
        store.record("mom")
        store.record("dad")

        assertEquals(mapOf("mom" to ContactUse(2, 2_000L), "dad" to ContactUse(1, 2_000L)), store.uses())
    }

    @Test
    fun aBlankKeyIsNotCounted() {
        store.record(" ")

        assertTrue(store.uses().isEmpty())
    }

    @Test
    fun survivesAReopenOverTheSameFile() {
        store.record("mom")

        assertEquals(1, ContactHistoryStore(prefs).uses().getValue("mom").count)
    }

    @Test
    fun keepsTheMostUsedWhenFull() {
        store.record("favorite")
        store.record("favorite")
        repeat(ContactHistoryStore.MAX_ENTRIES) {
            clock++
            store.record("contact $it")
        }

        val uses = store.uses()
        assertEquals(ContactHistoryStore.MAX_ENTRIES, uses.size)
        assertTrue("favorite" in uses)
        assertTrue("the oldest single use goes first", "contact 0" !in uses)
    }

    @Test
    fun anUnreadableFileReadsAsEmpty() {
        prefs.putString("uses", "not json")

        assertTrue(store.uses().isEmpty())
    }

    @Test
    fun clearingThePreferenceFileEmptiesIt() {
        store.record("mom")

        prefs.clear()

        assertTrue("nothing is cached in memory", store.uses().isEmpty())
    }
}
