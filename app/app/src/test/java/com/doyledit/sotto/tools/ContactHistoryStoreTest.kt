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

    @Test
    fun aNewContactIsNeverEvictedTheMomentItIsRecorded() {
        repeat(ContactHistoryStore.MAX_ENTRIES) {
            clock++
            store.record("regular $it")
            store.record("regular $it")
        }

        store.record("newcomer")

        val uses = store.uses()
        assertEquals(ContactHistoryStore.MAX_ENTRIES, uses.size)
        assertEquals(ContactUse(1, clock), uses["newcomer"])
        assertTrue("the least used, then oldest, entry made room", "regular 0" !in uses)
    }

    @Test
    fun separateStoresOverOneFileNeverLoseACount() {
        // The SMS executor, the call executor and the speech bias each build their own store over
        // the same file, so the lock has to be shared, not per instance.
        val stores = List(4) { ContactHistoryStore(prefs) }
        val threads =
            stores.map { subject ->
                Thread { repeat(RECORDS_PER_THREAD) { subject.record("mom") } }
            }

        threads.forEach(Thread::start)
        threads.forEach(Thread::join)

        assertEquals(stores.size * RECORDS_PER_THREAD, store.uses().getValue("mom").count)
    }

    private companion object {
        const val RECORDS_PER_THREAD = 250
    }
}
