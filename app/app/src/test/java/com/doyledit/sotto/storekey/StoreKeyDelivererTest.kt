// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.Base64

@OptIn(ExperimentalCoroutinesApi::class)
class StoreKeyDelivererTest {
    private class FakeVault(
        private val key: ByteArray = ByteArray(32) { 9 },
        private val fail: Boolean = false,
    ) : KeyVault {
        var creations = 0

        override suspend fun loadOrCreateStoreKey(): ByteArray {
            creations++
            if (fail) error("store key file is unreadable")
            return key
        }

        override suspend fun install(key: ByteArray) = error("delivery never installs a key")
    }

    private class FakeUnlockClient(
        private val readiness: Readiness,
        private val unlockOk: Boolean = true,
    ) : StoreUnlockClient {
        var deliveredKey: String? = null

        override suspend fun readiness() = readiness

        override suspend fun unlock(keyB64: String): Boolean {
            deliveredKey = keyB64
            return unlockOk
        }
    }

    @Test
    fun lockedMacDeliversTheBase64Key() =
        runBlocking {
            val vault = FakeVault()
            val client = FakeUnlockClient(Readiness.Locked)

            val outcome = StoreKeyDeliverer(vault, client).ensureUnlocked()

            assertEquals(Outcome.Delivered, outcome)
            assertEquals(Base64.getEncoder().encodeToString(ByteArray(32) { 9 }), client.deliveredKey)
        }

    @Test
    fun readyMacIsANoOpAndNeverTouchesTheKey() =
        runBlocking {
            val vault = FakeVault()
            val client = FakeUnlockClient(Readiness.Ready)

            val outcome = StoreKeyDeliverer(vault, client).ensureUnlocked()

            assertEquals(Outcome.AlreadyUnlocked, outcome)
            assertEquals("the key is never read when not locked", 0, vault.creations)
            assertEquals(null, client.deliveredKey)
        }

    @Test
    fun unavailableMacIsANoOp() =
        runBlocking {
            val vault = FakeVault()
            val client = FakeUnlockClient(Readiness.Unavailable)

            val outcome = StoreKeyDeliverer(vault, client).ensureUnlocked()

            assertEquals(Outcome.NotLocked, outcome)
            assertEquals(0, vault.creations)
        }

    @Test
    fun aFailedUnlockPostIsReportedFailed() =
        runBlocking {
            val outcome =
                StoreKeyDeliverer(FakeVault(), FakeUnlockClient(Readiness.Locked, unlockOk = false)).ensureUnlocked()

            assertEquals(Outcome.Failed, outcome)
        }

    @Test
    fun aVaultThatCannotProvideTheKeyIsReportedFailedNotThrown() =
        runBlocking {
            val outcome =
                StoreKeyDeliverer(FakeVault(fail = true), FakeUnlockClient(Readiness.Locked)).ensureUnlocked()

            assertEquals(Outcome.Failed, outcome)
        }

    @Test
    fun aProbeThatHangsPastTheDeadlineIsNotLocked() =
        runTest {
            val slow =
                object : StoreUnlockClient {
                    override suspend fun readiness(): Readiness {
                        delay(60_000)
                        return Readiness.Locked
                    }

                    override suspend fun unlock(keyB64: String) = true
                }
            val outcome = StoreKeyDeliverer(FakeVault(), slow, timeoutMillis = 15_000).ensureUnlocked()
            assertEquals(Outcome.NotLocked, outcome)
        }

    @Test
    fun concurrentCallsUnlockOnlyOnce() =
        runTest {
            val client =
                object : StoreUnlockClient {
                    var unlocks = 0
                    private var unlocked = false

                    override suspend fun readiness() = if (unlocked) Readiness.Ready else Readiness.Locked

                    override suspend fun unlock(keyB64: String): Boolean {
                        unlocks++
                        unlocked = true
                        return true
                    }
                }
            val deliverer = StoreKeyDeliverer(FakeVault(), client)

            val outcomes = awaitAll(async { deliverer.ensureUnlocked() }, async { deliverer.ensureUnlocked() })

            assertEquals("the mutex serializes, so the epoch is bumped once, not twice", 1, client.unlocks)
            assertTrue("one caller delivered", outcomes.contains(Outcome.Delivered))
            assertTrue("the other saw it already unlocked", outcomes.contains(Outcome.AlreadyUnlocked))
        }
}
