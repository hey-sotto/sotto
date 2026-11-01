// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The catalog is fetched once per drained session so the cache (which the erase reads) is
 * current without the user opening the Tools screen, and never holds up the first push.
 */
class CatalogRefreshingListenerTest {
    private val job = SupervisorJob()
    private val scope = CoroutineScope(job + Dispatchers.IO)

    @After
    fun tearDown() = runBlocking { job.cancelAndJoin() }

    private class Recorder : SyncSessionListener {
        val events = mutableListOf<String>()

        override suspend fun onRemote(change: SyncChange) {
            events += "remote:${change.id}"
        }

        override suspend fun afterDrain() {
            events += "drained"
        }
    }

    @Test
    fun afterDrainStartsARefreshWithoutWaitingForIt() =
        runBlocking {
            val started = CompletableDeferred<Unit>()
            val release = CompletableDeferred<Unit>()
            val inner = Recorder()
            val listener =
                CatalogRefreshingListener(inner, scope) {
                    started.complete(Unit)
                    release.await()
                }

            // Returns although the refresh is still blocked: the push must not wait on the Mac.
            listener.afterDrain()

            withTimeout(5_000) { started.await() }
            assertEquals(listOf("drained"), inner.events)
            assertTrue(release.complete(Unit))
        }

    @Test
    fun aFailingRefreshNeverReachesTheSession() =
        runBlocking {
            val ran = CompletableDeferred<Unit>()
            val listener =
                CatalogRefreshingListener(Recorder(), scope) {
                    ran.complete(Unit)
                    error("offline")
                }

            listener.afterDrain()

            withTimeout(5_000) { ran.await() }
            assertTrue(ran.isCompleted)
        }

    @Test
    fun remoteRecordsPassStraightThrough() =
        runBlocking {
            val inner = Recorder()
            var refreshed = false
            val listener = CatalogRefreshingListener(inner, scope) { refreshed = true }

            listener.onRemote(SyncChange(SyncEntity.Chat, "c1", SyncOp.Delete, 1L, "mac"))

            assertEquals(listOf("remote:c1"), inner.events)
            assertFalse(refreshed)
        }
}
